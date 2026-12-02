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


def payload(*tabs, sequence=1, uncertain=False, client=None):
    return json.dumps(dict(client=client or str(uuid4()), sequence=sequence,
                           tabs=tabs, uncertain=uncertain)).encode()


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
    receiver.stop()
    assert receiver.label_for(snap()) == ""
    receiver.stop()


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
