"""Offline samples for the Tailscale diagnostics."""

from types import SimpleNamespace

import pytest

from research import pi_network

HOST = "library.example.ts.net"
PONG = f"pong from {HOST} (100.64.0.2) via "


def test_report_distinguishes_first_relay_and_subsequent_direct_replies():
    log = "\n".join([PONG + "DERP(mia) in 210ms", PONG + "192.0.2.1:41641 in 1.5ms",
                     PONG + "[2001:db8::1]:1234 in 500\u00b5s", "ignored diagnostics"])
    assert pi_network.report(log) == [
        "DERP mia  replies=1  median_ms=210.00  min_ms=210.00  max_ms=210.00",
        "direct  replies=2  median_ms=1.00  min_ms=0.50  max_ms=1.50",
        "last_reply=direct",
    ]


def test_unknown_path_never_prints_raw_location():
    assert pi_network.report(PONG + "unrecognized-site in 1.2s") == [
        "unknown  replies=1  median_ms=1200.00  min_ms=1200.00  max_ms=1200.00",
        "last_reply=unknown",
    ]
    assert pi_network.report("timeout") == []


@pytest.mark.parametrize("host", ["--verbose", "localhost", "pi.example.ts.net:443",
                                  "https://pi.example.ts.net", "pi.example.ts.net/path"])
def test_rejects_flags_and_non_tailnet_names(host):
    with pytest.raises(SystemExit):
        pi_network.main([host])


def test_summary_omits_private_fields_on_partial_failure(monkeypatch, capsys):
    monkeypatch.setattr(pi_network.shutil, "which", lambda _: "tailscale")
    calls = []

    def fake_run(command, **kwargs):
        assert kwargs["capture_output"] and kwargs["timeout"] > 0
        calls.append(command)
        if command[1] == "ping":
            return SimpleNamespace(stdout=PONG + "DERP(mia) in 309ms", returncode=1)
        raw = '{"UDP":true,"IPv6":false,"GlobalV4":"192.0.2.1:234","UPnP":"private"}'
        return SimpleNamespace(stdout=raw, returncode=0)

    monkeypatch.setattr(pi_network.subprocess, "run", fake_run)
    assert pi_network.main([HOST, "--count", "2", "--netcheck"]) == 1
    assert calls == [
        ["tailscale", "ping", "--c=2", "--until-direct=false", "--timeout=3s", HOST],
        ["tailscale", "netcheck", "--format=json"],
    ]
    out, err = capsys.readouterr()
    for item in [HOST, "100.64.0.2", "192.0.2.1", "private"]:
        assert item not in out + err
    assert "UDP=yes" in out and "IPv6=no" in out and "UPnP=unknown" in out
    assert "replies=1" in out and "failed" in err
