# Check the private library network path

Use this diagnostic when a cached track is fast on the desktop but a lookup on
the [private Pi library](pi-library.md) takes longer than expected.

Run the following from the checkout on Windows with Python 3.11 or newer and the
Tailscale CLI on PATH. Replace the example with the full Tailscale machine name
from the trusted library URL. Omit the scheme and port.

```powershell
py -3.12 research/pi_network.py pi.example.ts.net --count 10 --netcheck
```

The script runs Tailscale ping with repeated probes even after a direct reply.
It groups successful round trips by route, shows the last reply and prints
the requested count. Check how many replies actually arrived. With
`--netcheck`, Tailscale also probes local network conditions. Run that check
on the other device as well if its Tailscale CLI is available.

The summary omits machine names, addresses, raw command output and credentials.
The hostname remains part of the local command line and shell history. The
script never loads Lyrica settings or contacts the library API.

## Read the results

- A first `DERP` reply can precede a direct connection. If all replies remain
  on a relay, compare a second run after both machines have been active.
- `direct` indicates a peer connection for those replies. A reachable Pi on
  a local network can still use a relay. Keep using its configured HTTPS name
  and library ID in either case.
- `UDP=no` or `MappingVariesByDestIP=yes` warrants checking the affected
  network with its administrator. A successful UDP check on one device alone
  cannot establish that the pair can connect directly. Test each endpoint
  on another trusted network, one change at a time.
- If a network lacks IPv6, compare the IPv4 results at both ends. The port
  mapping flags describe what Tailscale detected. Leave router configuration,
  firewall policy and service exposure unchanged during diagnosis.
- `unknown` means the CLI did not provide a recognized value. Run the native
  tools locally for details and keep their raw output private.

Compare the route medians with desktop timings from
[`research/latency.py`](../research/latency.py). Ping measures round trips.
Opening an HTTPS connection, querying SQLite, transferring covers and waiting
for providers can each add time. Run measurements from the same machine and
network when comparing releases.
