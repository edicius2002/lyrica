# Private Raspberry Pi library rollout

Proposed December 23, 2026. Status reviewed December 27, 2026 for Lyrica 0.2.9.
Use the [deployment guide](../../pi-library.md) for setup and rollback commands.

## Architecture

The Pi owns the SQLite archive. Each desktop reads its own cache first and
synchronizes through the authenticated service. Only that service opens the
live central database. Keep SQLite files off shared network drives.

The pilot uses private Tailscale HTTPS on port 43831, forwarded to loopback
port 43830. The client also accepts HTTPS on port 443. Keep the trusted SSH
tunnel available until each migrated device passes its offline checks.

## Verified

- [x] On one Windows installation, the configured HTTPS service returned 401
  without credentials and 200 with credentials. Protocol version 1, the
  library ID and the refresh capability matched the client configuration.
- [x] The existing SSH cache remained selected through
  `LYRICA_LIBRARY_CACHE_ORIGIN`. Its stored ID matched the service.
  SQLite reported no integrity errors. No edits, conflicts, unbound changes
  or player covers were waiting at the time of inspection.
- [x] Automated tests cover local cache pressure, preserving pending edits,
  checking both routes before linking a cache, rejection of another library
  and refreshing updated content with two clients on loopback.
- [x] A daily desktop backup task completed successfully. The most recent
  snapshot passed an isolated restore with matching library ID and table
  counts. SQLite integrity and foreign key checks passed.
- [x] Two independent clients connected to the restored service on loopback.
  Replaying a timing edit advanced the revision only once. A competing stale
  edit returned 409. The saved revision survived reopening the restored copy.

## Remaining acceptance checks

- [ ] Confirm private Serve configuration, effective access rules, certificate
  validation and persistence after a Pi restart. Test from an excluded device.
  Keep the service off Funnel and avoid a direct LAN fallback.
- [ ] On two physical desktops, resolve a confirmed recording on A and
  replay it on B. Confirm provider reuse, then disconnect B and replay from
  its local cache. Reconnect after changing tracks and verify queued edits.
- [ ] Change lyrics or artwork on A and confirm B refreshes the active track
  without losing its timing adjustment. Check a conflicting edit, a reset to
  zero and an ambiguous Spotify match. Verify how users see and resolve conflicts.
- [ ] Exercise the packaged client after a restart. Test rollback through
  SSH with the same library ID and cache origin. Compare pending operations,
  aliases and revisions before and after the switch.
- [ ] Monitor the seven weekday backup slots for missed runs and gaps over
  24 hours. Repeat the isolated restore periodically. Protect credentials
  separately and review per-device token revocation before wider rollout.

## Recovery

For a transport failure, switch back to the verified SSH route while keeping
the client database and pending operations. For data loss, pause client
writes, restore a snapshot into a separate directory, check the library ID,
run `PRAGMA integrity_check` and `PRAGMA foreign_key_check`, and compare
record counts. Reconcile operations newer than the snapshot before resuming
synchronization. Desktop caches contain only a subset of the archive.
