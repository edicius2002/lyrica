# Raspberry Pi library design and acceptance criteria

This design records the December 2026 proposal for shared lyric lookup and source-specific offsets. Consult the [deployment guide](../../pi-library.md) for current operation and the [identity contract](../../song-identity-sessions-cache.md) for recording compatibility. The scope covers individual recordings. DJ recognition history remains local.

## Architecture

| Component | Responsibility |
| --- | --- |
| Windows application | Observe playback, correlate browser evidence, render lyrics, apply timing corrections, and retain a local cache. |
| Persistent SSH tunnel | Forward a local port to the library service on port 43830. Both endpoints bind to loopback. |
| Raspberry Pi service | Authenticate requests with a private token, resolve playback identity, and coordinate provider requests. |
| SQLite database | Store recording identities, source tracks, lyric revisions, provider outcomes, and manual adjustments. The service owns the database on the Pi. |

## Data model

- **Recording.** Assign an internal ID and retain artist, original title, search title, reliable duration, and edition qualifiers.
- **Source track.** Use a confirmed source and native identifier where available. Enforce uniqueness on the source and external ID when present. Without an ID, preserve provisional evidence including artist, original title, album, edition, and duration. Avoid combining ambiguous editions.
- **Timed lyrics.** Store the recording reference, provider provenance, revision, text, and available line and word timing. Preserve vocal roles and compatible partial results.
- **Correction.** Store signed milliseconds and a revision per source track. Convert seconds at the client boundary.
- **Provider outcome.** Record the validated query identity, provider, result, attempt time, and next eligible retry.

Use a YouTube ID only for a supported URL whose tab matches the Windows session. For Spotify Web, validate the active player link independently of the open playlist. Preserve the Windows application identity for desktop Spotify. Use a verifiable SoundCloud track reference where available. Send only the required ID. Bind each identifier to the observation that confirmed playback.

A music video at +2,000 ms, a Spotify recording at −250 ms, and another video at 0 ms require independent corrections. YouTube and YouTube Music have separate namespaces. Spotify Web and desktop playback may share a track only when the same Spotify ID is established. Reuse lyrics only across compatible recordings. Preserve video-cut compensation as a separate operation.

## Lookup and recovery

1. Resolve a new track or stronger identity evidence. Seeks, pauses, and extension heartbeats should preserve an existing lookup.
2. Display a valid local result immediately. Consult the service for a miss or required revision check.
3. Resolve the source track, recording, and compatible stored assets before contacting providers. Reuse provider validation and candidate selection logic.
4. Group concurrent queries by validated identity. Claim work in a short transaction with an expiration time. Perform provider calls outside the transaction and commit results only while the claim remains valid. Recover abandoned work after a restart.
5. Retain a seven-day retry interval for confirmed absence and progressive backoff for temporary failures. Preserve valid lyrics through network failures. During an SSH outage, use local results and defer new remote work until reconnection.

## Acceptance criteria

| Area | Required checks |
| --- | --- |
| Playback | Verify versioned browser observations, two videos of the same song, ambiguous tabs, changing IDs, and the absence of an external ID. |
| Library | Exercise schema migrations, simultaneous requests, provider call counts, partial results, positive cache reuse, and negative cache expiration. |
| Client | Test YouTube A → Spotify → YouTube B → YouTube A. Each occurrence must recover the appropriate correction. Persist pending operations and revisions. Retries must be idempotent and handle revision conflicts. |
| Migration | Run a dry run before an idempotent import. Report imported, skipped, and incompatible records. Preserve provenance, timestamps, partial data, and negative outcomes. Keep unbound legacy browser offsets separate. |
| Deployment | Check the host, architecture, operating system, Python and SQLite versions, storage, and connectivity. Test isolated installation, supervision, restart, tunnel interruption, backup, and restoration. |

A successful validation restores the same lyrics and correction after both devices restart. Repeated lookups with complete cached results must avoid redundant provider calls. Verify offline operation before switching a client to shared mode.
