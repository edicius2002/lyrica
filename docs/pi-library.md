# Private lyrics library on a Raspberry Pi

Windows follows playback and displays lyrics. The Pi queries providers and keeps
a shared library. Once Windows has a complete result, it can show that track
again while the Pi is offline. Each source track has its own sync offset, so
adjusting a YouTube video leaves the Spotify recording and other videos alone.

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

## Connect Windows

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
2. In PowerShell, run `Test-NetConnection 127.0.0.1 -Port 43830`. If it fails,
   check the tunnel process and SSH alias. For Tailscale, check the device
   name in `tailscale status`. A listening port only confirms the local end.
3. On the Pi, run `systemctl --user is-active lyrica-library.service`.
   Follow lookups with `journalctl _SYSTEMD_USER_UNIT=lyrica-library.service -f`
   while playing a new track. Check `%LOCALAPPDATA%\Lyrica\lyrica.log` on
   Windows for playback and startup errors.

## Back up and import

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
