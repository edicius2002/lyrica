import json
from dataclasses import replace
from datetime import UTC, datetime
from http.client import HTTPConnection
from socket import create_connection
from uuid import uuid4

import pytest

from lyrica import browser_source as bs
from lyrica.sessions.base import Snapshot


def tab(site="YouTube Music", title="Dirty Disco", artist="Zomboy", duration=240, position=30):
    return dict(site=site, title=title, artist=artist, duration=duration, position=position)


def snap(**changes):
    return replace(Snapshot(app="chrome.exe", title="Dirty Disco", artist="Zomboy",
                            duration=240, position=30, updated_at=datetime.now(UTC),
                            ok=True, playing=True), **changes)


def payload(*tabs, sequence=1, uncertain=False, client=None, version=1, browser=None):
    obj = dict(client=client or str(uuid4()), sequence=sequence, tabs=tabs, uncertain=uncertain)
    if version != 1:
        obj["version"] = version
    if browser is not None:
        obj["browser"] = browser
    return json.dumps(obj).encode()


@pytest.fixture
def observations(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(bs, "monotonic", lambda: now[0])
    reports = bs._Observations()
    client = str(uuid4())

    def publish(*tabs, **fields):
        fields.setdefault("client", client)
        reports.publish(*bs._report(payload(*tabs, **fields), now[0]))

    return reports, publish, now


@pytest.mark.parametrize(("family", "windows", "mac"), [
    ("brave", "Brave", "com.brave.Browser"),
    ("brave", "Brave.UserData.Profile3", "com.brave.Browser.beta"),
    ("edge", "msedge.exe", "com.microsoft.edgemac"),
    ("opera", "Opera GX", "com.operasoftware.OperaGX"),
    ("vivaldi", "vivaldi.exe", "com.vivaldi.Vivaldi"),
    ("chromium", "chromium", "org.chromium.Chromium"),
    ("arc", "Arc.exe", "company.thebrowser.Browser"),
])
def test_dj_reports_are_bound_to_the_playing_browser_on_both_platforms(
        observations, family, windows, mac):
    from lyrica.sessions.macos import snapshot_from_payload

    reports, publish, _ = observations
    video = tab("YouTube", "KOBOSIL - EMOTIONAL SCHRANZ SET (live @ HIVE Festival 2026)",
                "Kobosil", 5010.681, 1232)
    publish(dict(video, external_id="abcdefghijk", dj_set=True, recognition="listening"),
            browser=family, version=3)
    publish(dict(video, external_id="zzzzzzzzzzz"), version=2, client=str(uuid4()))
    selected = snap(app=windows, **{k: v for k, v in video.items() if k != "site"})
    apple = snapshot_from_payload(dict(bundleIdentifier=mac, title=selected.title,
                                       artist="Kobosil", playing=True, duration=5010.681,
                                       elapsedTime=1232))
    for session in (selected, apple):
        assert session.is_browser
        assert reports.identity_for(session) == bs.BrowserIdentity(
            "youtube", "abcdefghijk", recognition="listening", dj_set=True)
        assert reports.identity_for(replace(session, position=1300)) is None
    assert reports.identity_for(replace(selected, app="chrome.exe")).external_id == "zzzzzzzzzzz"
    assert reports.identity_for(replace(selected, app="notbrave.exe")) is None
    publish(version=3, browser=family, client=str(uuid4()), uncertain=True)
    assert reports.identity_for(selected) is None


@pytest.mark.parametrize("browser", ["", "unknown", "notbrave.exe", 1, ["chrome"]])
def test_unrecognized_report_browser_is_rejected(browser):
    with pytest.raises(ValueError):
        bs._report(payload(tab(), version=3, browser=browser), 0)


def test_clock_and_explicit_title_credit_select_only_the_matching_tab(observations):
    reports, publish, now = observations
    publish(tab("YouTube", position=120), tab())
    selected = snap(title="Zomboy - Dirty Disco", artist="TheSilentDubstep")
    assert reports.label_for(selected) == "YouTube Music"
    assert reports.label_for(replace(selected, position=120)) == "YouTube"
    assert reports.label_for(replace(selected, title="New single")) == ""
    now[0] += 6
    assert reports.label_for(replace(selected, position=36)) == "YouTube Music"
    assert reports.label_for(selected) == ""


@pytest.mark.parametrize("changes", [
    {"app": "Spotify.exe"}, {"app": "msedge.exe"}, {"app": "brave.exe"},
    {"app": "Chrome._crx_agimnkijcaahngcdmfeangaknmldooml.Default"},
    {"app": "Chrome._crx_unknown.Default"}, {"app": "notchrome.exe"},
    {"playing": False}, {"ok": False}, {"session_ambiguous": True}, {"artist": "Other"},
    {"duration": 250}, {"title": "Dirty Disco (Live)"}, {"position": 45},
])
def test_unrelated_or_contradictory_smtc_does_not_gain_a_label(observations, changes):
    reports, publish, _now = observations
    publish(tab())
    assert reports.label_for(snap(**changes)) == ""


def test_strong_match_can_survive_missing_clocks(observations):
    reports, publish, _now = observations
    publish(tab(duration=None, position=None))
    assert reports.label_for(snap(app="Chrome", duration=0, updated_at=None)) == "YouTube Music"


def test_native_id_waits_for_the_incoming_windows_timeline(observations):
    reports, publish, _ = observations
    publish(tab() | {"external_id": "aaaaaaaaaaa"}, version=2)
    assert reports.identity_for(snap(updated_at=None)) == bs.BrowserIdentity("youtube_music")
    assert reports.identity_for(snap(duration=0)) == bs.BrowserIdentity("youtube_music")
    assert reports.identity_for(snap()).external_id == "aaaaaaaaaaa"


@pytest.mark.parametrize("app", [
    "chrome.exe", "Chrome.UserData.Profile3", "Chrome.UserData.Default",
])
def test_instagram_reel_requires_two_compatible_clocks_with_only_a_page_title(observations, app):
    reports, publish, _now = observations
    publish(tab("Instagram", "Instagram", "", duration=79.479, position=2.8))
    selected = snap(app=app, title="Instagram", artist="", duration=79.479, position=2.88)
    assert reports.label_for(selected) == "Instagram"
    assert reports.label_for(replace(selected, duration=0)) == ""
    assert reports.label_for(replace(selected, updated_at=datetime(1601, 1, 1, tzinfo=UTC))) == ""
    assert reports.label_for(replace(selected, position=12)) == ""
    assert reports.label_for(replace(selected, duration=38.719)) == ""
    assert reports.label_for(replace(selected, title="Other tab")) == ""


def test_other_profiles_and_unknown_audible_tabs_invalidate_an_association(observations):
    reports, publish, _now = observations
    publish(tab())
    assert reports.label_for(snap()) == "YouTube Music"
    extra = str(uuid4())
    publish(tab(), client=extra)
    assert reports.label_for(snap()) == ""
    publish(sequence=2, client=extra, uncertain=True)
    assert reports.label_for(snap()) == ""
    publish(sequence=3, client=extra)
    assert reports.label_for(snap()) == "YouTube Music"
    publish(tab(), tab("Spotify Web", artist="", position=None), sequence=2)
    assert reports.label_for(snap()) == ""


def test_close_discarding_late_packets_and_expiration(observations):
    reports, publish, now = observations
    publish(tab(), sequence=5)
    publish(sequence=7)
    publish(tab(), sequence=6)
    assert reports.label_for(snap()) == ""
    publish(tab(), sequence=8)
    now[0] += bs._TTL
    assert reports.label_for(snap()) == ""
    reports.expire()
    assert all(not r.tabs for r in reports.latest.values())
    publish(tab(), sequence=8)
    assert reports.label_for(snap()) == ""
    publish(tab(), sequence=9)
    assert reports.label_for(snap()) == "YouTube Music"


def test_profile_limit_never_silently_drops_a_competing_observation(observations, monkeypatch):
    reports, publish, now = observations
    monkeypatch.setattr(bs, "_MAX_CLIENTS", 1)
    publish(tab())
    publish(tab("SoundCloud"), client=str(uuid4()))
    assert len(reports.latest) == 1
    assert reports.label_for(snap()) == ""
    now[0] += bs._TTL
    publish(tab("SoundCloud"), client=str(uuid4()))
    assert reports.label_for(snap()) == "SoundCloud"


@pytest.fixture
def receiver(monkeypatch):
    monkeypatch.setattr(bs, "_PORT", 0)
    source = bs.BrowserSource()
    assert source.label_for(snap()) == ""
    assert source.start()
    yield source
    source.stop()


def request(receiver, method="POST", path="/v1/tabs", body=None, **headers):
    conn = HTTPConnection(*receiver._server.server_address, timeout=2)
    try:
        conn.request(method, path, body=body, headers=headers)
        response = conn.getresponse()
        return response.status, response.getheader("Access-Control-Allow-Origin")
    finally:
        conn.close()


def test_http_accepts_only_the_companion_on_literal_loopback(receiver):
    headers = {"Origin": bs._ORIGIN, "Content-Type": "application/json"}
    body = payload(tab())
    assert request(receiver, method="GET", **headers)[0] == 501
    assert request(receiver)[0] == 403
    for header in [{"Origin": "null"}, {"Origin": "https://www.instagram.com"},
                   {"Origin": bs._ORIGIN + "x"}, {"Host": "untrusted.test"}]:
        assert request(receiver, **(headers | header)) == (403, None)
    assert request(receiver, path="/", **headers)[0] == 404
    assert request(receiver, Origin=bs._ORIGIN)[0] == 415
    assert request(receiver, body=b"{}", **headers)[0] == 400
    assert request(receiver, **(headers | {"Content-Length": str(bs._MAX_BODY + 1)}))[0] == 413
    assert receiver.label_for(snap()) == ""
    assert request(receiver, method="OPTIONS", **headers) == (204, bs._ORIGIN)
    assert request(receiver, body=body, **headers) == (204, bs._ORIGIN)
    assert receiver.label_for(snap()) == "YouTube Music"
    assert receiver.identity_for(snap()) == bs.BrowserIdentity("youtube_music")
    receiver.stop()
    assert receiver.label_for(snap()) == ""
    assert receiver.identity_for(snap()) is None
    receiver.stop()


def test_brave_report_upgrades_mac_session_only_at_normal_speed(receiver):
    from lyrica.sessions.macos import snapshot_from_payload

    headers = {"Origin": bs._ORIGIN, "Content-Type": "application/json"}
    chapters = "0:00 A - One\n10:00 B - Two\n20:00 C - Three"
    data = dict(tab("YouTube", duration=3600), external_id="abcdefghijk", chapters=chapters)
    body = payload(data, version=3, browser="brave")
    assert request(receiver, body=body, **headers) == (204, bs._ORIGIN)
    assert receiver.identity_for(snap(duration=3600)) is None
    mac = dict(bundleIdentifier="com.brave.Browser", title="Dirty Disco", artist="Zomboy",
               elapsedTime=30, duration=3600, playing=True)
    assert receiver.identity_for(snapshot_from_payload(mac)).chapters == chapters
    helper = dict(mac, bundleIdentifier="com.brave.Browser.helper",
                  parentApplicationBundleIdentifier="com.brave.Browser")
    assert receiver.identity_for(snapshot_from_payload(helper)).chapters == chapters
    assert receiver.identity_for(snapshot_from_payload(dict(mac, playbackRate=2))) is None


@pytest.mark.parametrize(("site", "source", "external_id"), [
    ("YouTube", "youtube", "aaaaaaaaaaa"), ("YouTube Music", "youtube_music", "aaaaaaaaaaa"),
    ("Spotify Web", "spotify", "a" * 22), ("SoundCloud", "soundcloud", "1234"),
    ("Instagram", "instagram", "Dd1gQBsCWE8"),
])
def test_versioned_identity_expires_and_is_bound_to_the_selected_track(
        observations, site, source, external_id):
    reports, publish, now = observations
    selected = snap()
    publish(tab(site=site) | {"external_id": external_id}, version=2)
    assert reports.identity_for(selected) == bs.BrowserIdentity(source, external_id)
    assert reports.label_for(selected) == site
    assert reports.identity_for(replace(selected, title="Different track")) is None
    publish(tab(site=site), version=2, sequence=2)
    assert reports.identity_for(selected) == bs.BrowserIdentity(source)
    now[0] += bs._TTL
    assert reports.identity_for(selected) is None


def test_videos_with_matching_song_credits_need_one_matching_clock(observations):
    reports, publish, _ = observations
    one = tab(site="YouTube") | {"external_id": "aaaaaaaaaaa"}
    two = one | {"external_id": "bbbbbbbbbbb"}
    publish(one, two, version=2)
    assert reports.identity_for(snap()) is None
    publish(one, two | {"position": 90}, version=2, sequence=2)
    assert reports.identity_for(snap(position=90)).external_id == "bbbbbbbbbbb"


@pytest.mark.parametrize(("site", "external_id"), [
    ("YouTube", "short"), ("Spotify Web", "https://open.spotify.com/track/private"),
    ("SoundCloud", "slug/track"), ("Instagram", "../../abc"), ("YouTube", 12345),
])
def test_versioned_reports_reject_invalid_source_ids(site, external_id):
    with pytest.raises(ValueError):
        bs._report(payload(tab(site=site) | {"external_id": external_id}, version=2), 0)


def test_old_reports_cannot_claim_external_ids():
    with pytest.raises(ValueError):
        bs._report(payload(tab() | {"external_id": "aaaaaaaaaaa"}), 0)
    with pytest.raises(ValueError):
        bs._report(payload(tab(), version=3), 0)


@pytest.mark.parametrize("fields", [
    {"client": "new"}, {"sequence": True}, {"uncertain": 1}, {"tabs": [tab()] * 17},
    {"tabs": [tab(site="Other")]}, {"tabs": [tab(position=-1)]}, {"tabs": [tab(duration=False)]},
    {"tabs": [tab(position=float("nan"))]}, {"tabs": [tab() | {"url": "https://example.org/"}]},
    {"tabs": [tab(title="https://example.org/")]}, {"tabs": [tab(artist="x" * 257)]},
])
def test_invalid_observations_rejected(fields):
    raw = json.loads(payload(tab())) | fields
    with pytest.raises(ValueError):
        bs._report(json.dumps(raw).encode(), 0)


def test_busy_port_leaves_optional_receiver_disabled(receiver, monkeypatch):
    monkeypatch.setattr(bs, "_PORT", receiver._server.server_address[1])
    second = bs.BrowserSource()
    assert not second.start()
    assert second.label_for(snap()) == ""
    second.stop()


def test_shutdown_during_incomplete_post_closes_listener_and_discards_live_data(receiver):
    address = receiver._server.server_address
    headers = {"Origin": bs._ORIGIN, "Content-Type": "application/json"}
    assert request(receiver, body=payload(tab()), **headers)[0] == 204
    with create_connection(address, timeout=1) as conn:
        conn.sendall(b"POST /v1/tabs HTTP/1.1\r\n")
        assert receiver.label_for(snap()) == "YouTube Music"
        receiver.stop()
        assert receiver.label_for(snap()) == ""
        with pytest.raises(OSError), create_connection(address, timeout=1):
            pass
        assert receiver.start()
        assert receiver.label_for(snap()) == ""


def test_only_confirmed_youtube_can_attach_a_set_tag(observations):
    reports, publish, _ = observations
    data = tab(site="YouTube") | {"external_id": "aaaaaaaaaaa", "dj_set": True}
    publish(data, version=2)
    assert reports.identity_for(snap()).dj_set
    assert not reports.identity_for(snap(duration=0)).dj_set
    for extra in ({"external_id": ""}, {"site": "YouTube Music"}, {"dj_set": 1}):
        with pytest.raises(ValueError):
            bs._report(payload(data | extra, version=2), 0)


def test_only_confirmed_youtube_can_attach_chapters(observations):
    reports, publish, _ = observations
    rows = "0:00 A - B\n1:00 C - D\n2:00 E - F"
    data = tab(site="YouTube") | {"external_id": "aaaaaaaaaaa", "chapters": rows}
    publish(data, version=2)
    assert reports.identity_for(snap()).chapters == rows
    assert not reports.identity_for(snap(duration=0)).chapters
    for extra in ({"external_id": ""}, {"site": "YouTube Music"},
                  {"chapters": "https://example.org"}, {"chapters": "a" * 12001}):
        with pytest.raises(ValueError):
            bs._report(payload(data | extra, version=2), 0)
