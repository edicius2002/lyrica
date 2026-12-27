"""Summarize Tailscale ping and local network conditions without printing peer identifiers."""

import argparse
import ipaddress
import json
import re
import shutil
import statistics
import subprocess
import sys
from collections import defaultdict

_HOST = re.compile(r"[a-z0-9][a-z0-9-]{0,62}\.[a-z0-9][a-z0-9-]{0,62}\.ts\.net", re.IGNORECASE)
_PONG = re.compile(r"pong from .+ via (.+) in (\d+(?:\.\d+)?)(ms|s|us|\u00b5s|ns)")
_MS = {"ms": 1, "s": 1000, "us": 0.001, "\u00b5s": 0.001, "ns": 0.000001}


def _route(path):
    if match := re.fullmatch(r"DERP\(([a-z0-9]{2,5})\)", path):
        return "DERP " + match[1]
    if path.lower().startswith("peer-relay"):
        return "peer relay"
    host, _, port = path.rpartition(":")
    if port.isdecimal():
        try:
            ipaddress.ip_address(host.strip("[]"))
        except ValueError:
            return "unknown"
        return "direct"
    return "unknown"


def report(text):
    samples = defaultdict(list)
    last = "unknown"
    for line in text.splitlines():
        match = _PONG.fullmatch(line.strip())
        if match:
            path, elapsed, unit = match.groups()
            last = _route(path)
            samples[last].append(float(elapsed) * _MS[unit])
    if not samples:
        return []
    lines = []
    for route, values in samples.items():
        lines.append(f"{route}  replies={len(values)}  median_ms={statistics.median(values):.2f}"
                     f"  min_ms={min(values):.2f}  max_ms={max(values):.2f}")
    return [*lines, f"last_reply={last}"]


def conditions(raw):
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("Invalid netcheck output")
    fields = ("UDP", "IPv4", "IPv6", "MappingVariesByDestIP", "UPnP", "PMP", "PCP")
    return "  ".join(f"{field}={_flag(data.get(field))}" for field in fields)


def _flag(value):
    if value is True or value == "true":
        return "yes"
    if value is False or value == "false":
        return "no"
    return "unknown"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", help="Fully qualified machine.tailnet.ts.net name")
    parser.add_argument("--count", type=int, choices=range(1, 31), default=10, metavar="1-30")
    parser.add_argument("--netcheck", action="store_true", help="Also run local Tailscale netcheck")
    args = parser.parse_args(argv)
    if not _HOST.fullmatch(args.host):
        parser.error("Provide only the full .ts.net machine name")
    cli = shutil.which("tailscale")
    if not cli:
        print("Tailscale CLI unavailable", file=sys.stderr)
        return 1

    def run(*flags, timeout=20):
        # The validated hostname is the only user-controlled target. Never echo CLI logs.
        return subprocess.run(  # noqa: S603
            [cli, *flags], capture_output=True, encoding="utf8", errors="replace", timeout=timeout
        )

    try:
        response = run("ping", f"--c={args.count}", "--until-direct=false", "--timeout=3s",
                       args.host, timeout=5 * args.count + 10)
        lines = report(response.stdout)
        print(f"requested={args.count}")
        for line in lines:
            print(line)
        if args.netcheck:
            check = run("netcheck", "--format=json")
            if check.returncode:
                print("Local netcheck unavailable", file=sys.stderr)
                return 1
            print(conditions(check.stdout))
        if response.returncode or not lines:
            print("Ping failed or produced no recognizable replies", file=sys.stderr)
            return 1
    except (OSError, subprocess.TimeoutExpired, ValueError):
        print("Tailscale diagnostic unavailable, invalid or timed out", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
