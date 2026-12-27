# Desktop library cache

The [private library](pi-library.md) keeps one SQLite cache on each desktop.
After selecting a recording, the local worker reads its identity, saved
answer and effective offset in one read transaction. A queued local edit
takes precedence over the saved remote offset. The next selection sees any
changes committed since the previous read, including Spotify aliases and
newly ambiguous editions.

The first display does not require a write lock to record usage. The normal
background refresh records the last access on disk. The desktop also keeps the
keys and times of the last 128 successful selections in memory. It reuses
SQLite's stored answers and keeps no separate in-memory copy of mutable lyrics.

## Eviction

The default budget is 512 MiB of serialized answers per client. Set
`LYRICA_LIBRARY_CACHE_MB` to change it. When a write takes the store over
budget, the client tries to reduce usage to 80% of the limit.

1. Keep the newest answer, active recording and entries needed by pending
   edits, conflicts or cover uploads. These can take the cache over budget.
2. Remove the least recently accessed answers first, giving lower priority
   to tracks played fewer than twice in the last 128 cache hits.
3. If necessary, remove replayed tracks too, starting with the oldest access.

Background lookups never count as plays. Restarting the client resets the
replay window. Access times on disk survive restarts. SQLite may reuse freed
pages without shrinking the file. This policy leaves the Pi archive unchanged.
