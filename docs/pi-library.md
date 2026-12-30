# Private lyrics library on a Raspberry Pi

Windows follows playback and displays lyrics. The Pi queries providers and keeps
a shared library. Once Windows has a complete result, it can show that track
again while the Pi is offline. Each source track has its own sync offset, so
adjusting a YouTube video leaves the Spotify recording and other videos alone.

## Playback in 0.3.0

The desktop starts an authenticated HTTPS identity check in the background
while the overlay initializes. No track data is needed to establish this
connection. Local playback remains available during the check. The first
network request reuses the verified connection when possible.

Upgrade the Pi first. The 0.2.9 desktop can continue to use the same database
and API while other desktops upgrade. A 0.3.0 desktop also accepts a 0.2.9
server's original inline responses. Keep the library ID, token, cache origin
and data directory unchanged.

See [cover transfer](pi-transfer.md), [desktop caching](pi-cache.md) and
[network diagnostics](pi-network.md). The desktop preloads the next two
known segments in DJ mode. Ordinary media sessions report only the current
track. Browsing a playlist does not authorize speculative provider lookups.

## Set up the Pi

The [systemd user service](../deploy/lyrica-library.service) uses
`~/.local/share/lyrica-library/` as its working directory. Prepare these paths
under that directory before enabling it.

| Path | Contents |
| --- | --- |
| `venv/` | Python 3.11 or later with the dependencies from [pyproject.toml](../pyproject.toml) |
| `current` | A symlink to the deployed project directory containing `src/lyrica/` |
| `data/` | A writable directory for the library and runtime cache |
| `library.env` | A private file containing `LYRICA_LIBRARY_TOKEN` and optional provider credentials |

Generate a random token with `python3 -c "import secrets; print(secrets.token_hex(32))"`.
Set `LYRICA_LIBRARY_TOKEN` to that value on both machines. Keep the token out
of source control and restrict `library.env` to the service user. To look up
video cuts for confirmed video IDs, set `LYRICA_LIBRARY_VIDEO_CUTS=1` on the Pi.
Set it to `0` to disable cuts even when a YouTube API key is configured. With
the setting empty, a configured key enables cuts.

From the project root on the Pi, install the unit and check its status.

```sh
mkdir -p ~/.config/systemd/user
cp deploy/lyrica-library.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now lyrica-library.service
systemctl --user status lyrica-library.service
```

Enable lingering for the service user if the Pi should run the library without
an active login session.

## Private HTTPS through Tailscale

Keep the library bound to loopback. Check `tailscale serve status` first.
Use a dedicated private port, separate from any public Funnel listener.
For example, run the following on the Pi with the CLI connected to the
Tailscale daemon that owns the target machine name.

```sh
tailscale serve --bg --https=43831 http://127.0.0.1:43830
tailscale serve status
```

Verify that the new listener is tailnet only. Review [Tailscale grants](https://tailscale.com/docs/reference/syntax/grants)
for TCP 43831 and test from an excluded device. Check the privacy implications
of [certificate transparency](https://tailscale.com/docs/how-to/set-up-https-certificates)
before enabling certificates on a new host. See the [Serve reference](https://tailscale.com/docs/reference/tailscale-cli/serve)
for persistent settings. Never expose the library through Funnel.

### First installation on a new device

Use the exact HTTPS URL reported by Serve. The client accepts a fully qualified
`machine.tailnet.ts.net` name on 43831 or 443. Obtain the library ID from a
trusted installation or authenticated `GET /v1/info` on the Pi. The ID is
the 32-character value in `library_identity.id` and stays with the database.
Keep the token private. Supply both via the environment or beside the executable
in a private `.env` file.

```dotenv
LYRICA_LIBRARY_URL=https://pi.example.ts.net:43831
LYRICA_LIBRARY_ID=<verified library ID>
LYRICA_LIBRARY_TOKEN=<private value>
LYRICA_LIBRARY_CACHE_MB=512
```

For a new Windows installation, you can also place the
[PowerShell setup script](../deploy/connect-library.ps1) beside `Lyrica.exe`.
Run it from a private folder, substituting your trusted URL and ID.

```powershell
.\connect-library.ps1 -LibraryUrl https://pi.example.ts.net:43831 -LibraryId "replace-with-verified-library-id"
```

The script prompts for the token and verifies the server before creating
`.env`. It refuses to overwrite settings or take over an existing cache.
Keep the configured folder private. Share only the original clean package.

Each new device starts with an empty cache. Never copy a running client's
SQLite files or its pending edits to another device. The client verifies the
ID before synchronization. All pinned requests carry the expected ID and
check the response ID. TLS verification remains enabled.

### Upgrade an existing SSH cache

Update the Pi first. Close Lyrica, back up the local SQLite file and keep
the existing SSH tunnel open. From the installed Python project with its
dependencies, point `config.load` at the directory containing the existing
SSH settings. Replace the HTTPS origin and installation path as needed.

```python
import os
from pathlib import Path
from lyrica import config
from lyrica.library.client import link_library

config.load(Path(os.environ["LOCALAPPDATA"]) / "Programs" / "Lyrica")
origin = os.environ["LYRICA_LIBRARY_URL"]
identity = link_library(config.cache_root(), origin, "https://pi.example.ts.net:43831",
                        os.environ["LYRICA_LIBRARY_TOKEN"])
print(identity)
```

Only after both routes match, use the HTTPS settings above with the returned
ID and **also** set `LYRICA_LIBRARY_CACHE_ORIGIN=http://127.0.0.1:43830`
to the exact original URL. This selects the existing database even at offline
startup. Keep the origin setting after retiring SSH. For rollback, re-enable
the SSH tunnel and set only `LYRICA_LIBRARY_URL` back to that original address.
Keep the ID and cache origin to continue using the same edits.

Pinned clients revalidate active content in the background every two minutes.
Unchanged responses carry offset and retry metadata without image or lyric
bytes. The default soft limit of 512 MiB applies to serialized answers. When
over budget, the client removes older answers toward 80% of that limit,
protecting current and queued items. SQLite can reuse freed pages, so file
size may stay constant. Offsets, aliases, conflicts and queued images are
stored separately. The Pi archive is independent of this limit.

## Connect Windows through SSH

First verify that your SSH alias reaches the Pi and that you trust its host
key. The [tunnel script](../deploy/library-tunnel.ps1) uses noninteractive SSH
with strict host key checking. It forwards `127.0.0.1:43830` on Windows to the
same loopback address and port on the Pi.

From PowerShell in the project root, replace `music-library` with the alias
from your SSH configuration. Run one of the following commands.

```powershell
# Use the address configured for the SSH alias.
.\deploy\library-tunnel.ps1 -SshAlias music-library

# Try the Pi's Tailscale name first, then the configured address.
.\deploy\library-tunnel.ps1 -SshAlias music-library -TailscaleHost pi
```

Replace `pi` with the name that resolves to your server on Tailscale. Both
routes use the SSH alias's credentials and verify the same server key. If the
Tailscale connection fails or closes, the script tries the original address.
After that connection ends, it waits five seconds before starting another
cycle. To run the tunnel at sign-in, put a shortcut to PowerShell with
`-File`, the full script path and the selected arguments in `shell:startup`.

Save the following settings in `.env` beside `Lyrica.exe` and restart Lyrica.

```dotenv
LYRICA_LIBRARY_URL=http://127.0.0.1:43830
LYRICA_LIBRARY_TOKEN=<same private value as on the Pi>
LYRICA_BROWSER_SOURCE=1
```

The last setting enables the optional [Chrome companion](../browser/chrome),
which sends playback details to `127.0.0.1:43829`. Reload an existing unpacked
extension at `chrome://extensions` and refresh open music tabs to pick up video
ID detection. To return to local lookups, unset `LYRICA_LIBRARY_URL` in the
environment and the file, then restart Lyrica.

## What happens during playback

The Pi looks up lyrics and artwork in parallel. Windows can display whichever
arrives first and stores the complete response for replay. When upgrading,
update the Pi first, restart `lyrica-library.service` and verify it before
replacing the Windows client. If only one side supports progressive delivery,
the client still receives the complete response.

The client reuses up to three idle HTTP sessions per library. Each request
uses its own session until it returns. Concurrent workers share the initial
identity check and validate the pinned library ID on every response.
While waiting for a job, the client makes the first follow-up after 150 ms
and increases the delay to a maximum of 900 ms. Repeated connection failures
over at least three seconds add an offline indicator to the tray menu. It
clears after the next valid library response. Cached songs remain available.

The alternative interpretations of a track's metadata share a 12-second
budget for lyric provider waits. Cached results remain eligible after the
budget expires. Artwork runs separately. If a catalogue search fails,
the cover step skips that failed query for the rest of the same lookup.
The service logs elapsed milliseconds for the first preview, when available,
and the completed lookup. Network transport and desktop rendering happen
outside these measurements.

When enabled, video cut lookups have two separate workers. The server waits
up to 100 ms for a cut lookup before returning the available content. A
pending lookup can be checked again after two seconds. The server includes
cuts in the content version so later changes can reach the current track.

On a track change, Lyrica briefly keeps the current panel size. If lyrics are
still pending three seconds after the new card appears, the panel shrinks to
the card, even while paused. The lookup continues. If synced lyrics arrive for
the current track, the panel opens at the current playback position. A
completed search with no timed lyrics can shrink the panel sooner.

### Track identity and sync

The display may omit a channel name or parenthetical text. Matching uses the
original metadata, duration and version details. When Chrome identifies only
the platform, Lyrica can use a provisional key if enough metadata is available.
With an uncertain source, edits stay unassigned.

Spotify desktop may report metadata before the new timeline. Windows shows
the title while it waits for confirmation. Matching uses artist, title and
album, checks the track number when both records have one, and allows a
one-second difference in duration. A unique match restores the lyrics and
offset, including from the local cache. An ambiguous match leaves the offset
pending.

Windows applies edits immediately and retries synchronization on reconnect.
It keeps both sides of a conflict until the next explicit edit. Resetting
an offset to zero also syncs.

Update both the desktop and Pi to sync offsets beyond 30 seconds. If an older
Pi rejects a correction, Lyrica keeps it on that desktop and continues syncing
other tracks. After updating the Pi, adjust the track again to send the value.

### Artwork

The Pi prefers matching catalogue artwork. If it is missing, Windows can
submit the player's thumbnail for a confirmed video ID or a uniquely matched
Spotify edition. Different videos with identical credits can keep different
images. Windows queues offline submissions in SQLite.

After a catalogue connection failure, the Pi retries after 30 seconds and
doubles the delay on consecutive failures up to 30 minutes. A completed search
without a match stays cached for 14 days. Retries run during playback or when
the track plays again.

## Where the data lives

The main database on the Pi is `~/.local/share/lyrica-library/data/library.sqlite3`.
It stores provider results and the selected lyrics separately. A cache entry
can represent a failed search, so its count does not measure lyric coverage.

| SQLite table | What to look for |
| --- | --- |
| `recordings` | Recording metadata and the selected lyrics in `result` under `lyrics` |
| `provider_cache` | Cached results, misses, provider states, failure reasons and retry times |
| `source_tracks` | Source IDs, recording links, sync offsets and revisions |
| `covers` and `player_covers` | Image bytes and links to player artwork |
| `offset_operations` | Sync edits and their revisions |

The Pi also caches catalogue matches in `data/runtime/matches/` and images in
`data/runtime/covers/`. Windows keeps a separate SQLite file per library
endpoint under `%LOCALAPPDATA%\Lyrica\library\` by default. It holds cached
answers, pending edits and queued artwork. `LYRICA_CACHE_DIR` overrides the
Windows cache root.

## Diagnose a missing lyric

1. Check whether the panel opens for a previously cached song. A cached hit
   alone cannot confirm that the Pi is reachable.
2. For HTTPS, check the Pi in `tailscale status`, then verify that an unauthenticated request to `/v1/info` returns 401. For SSH, in PowerShell run `Test-NetConnection 127.0.0.1 -Port 43830`. If it fails,
   check the tunnel process and SSH alias. For Tailscale, check the device
   name in `tailscale status`. A listening port only confirms the local end.
3. On the Pi, run `systemctl --user is-active lyrica-library.service`.
   Follow lookups with `journalctl _SYSTEMD_USER_UNIT=lyrica-library.service -f`
   while playing a new track. Check `%LOCALAPPDATA%\Lyrica\lyrica.log` on
   Windows for playback and startup errors.

## Back up and import

The optional [backup script](../deploy/library-backup.py) runs on a trusted
desktop with Python 3.11+ and OpenSSH. It uses the configured SSH alias
and host key, makes a consistent backup on the Pi and verifies the downloaded
database and library ID before replacing one of seven weekday slots.
Schedule it daily while the desktop can reach the Pi. Use a private destination.

```powershell
python deploy/library-backup.py music-library pi.example.ts.net pi.local "$env:LOCALAPPDATA\Lyrica\library\pi-backups" "replace-with-verified-library-id"
```

Test restores in isolation before switching the live database. Keep the
token separately. Pause synchronization if restoring an older revision.

Before an upgrade, use `sqlite3.Connection.backup()` to copy the live database
and run `PRAGMA integrity_check` on the copy. Expect `ok`. Store `library.env`
privately alongside your recovery materials. Keep the previous release until
you have verified the new one.

To import a Windows library, transfer `cache/` and the `offsets` map in
`settings.json` to a private import directory. Run a dry run on the Pi.

```sh
base="$HOME/.local/share/lyrica-library"
export PYTHONPATH="$base/current/src" LYRICA_CACHE_DIR="$base/data/runtime"
"$base/venv/bin/python" -m lyrica.library.migrate \
  --root "$base/import/windows" --db "$base/data/library.sqlite3"
```

Review the report before repeating the command with `--apply`. The importer
preserves newer Pi offsets and reports existing or incompatible entries. To
reuse artwork and catalogue matches, copy `covers/` and `matches/` into
`data/runtime/` with timestamps and existing files preserved.

Legacy Chrome offsets retain their original keys. For a registered track
without a previous correction, replace `--root` and its argument with
`--assign-offset 'original key' --to-track ID`. Review the dry run before
adding `--apply`.
