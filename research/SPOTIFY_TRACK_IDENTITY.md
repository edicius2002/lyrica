# Spotify track identity and playback confirmation

## Identity by source

Windows reports the publishing application through `SourceAppUserModelId`. Content properties include artist, title, album, and track number. The media interface used by Lyrica exposes separate content and timeline events. `LastUpdatedTime` timestamps a timeline update. It does not identify a Spotify catalog track.

For Spotify Web, the [browser companion](../browser/chrome/playback.js) can compare the active player's track link with playback evidence. A playlist link may refer to other music. The [library contract](../src/lyrica/library/contract.py) prefers a confirmed source and external ID. Desktop playback may require an identity derived from application, artist, title, album, and duration rounded to milliseconds. Duration also contributes to recording lookup.

The [Windows reader](../src/lyrica/sessions/windows.py) can combine cached metadata with an independent timeline query. The [notification mechanism](../src/lyrica/sessions/notifications.py) therefore requires tests for both event orders.

Spotify's Web API can return `item.id` for a track with OAuth and `user-read-currently-playing`. Account playback may refer to a different device or lack an identifiable item. Device IDs can change. Market relinking can associate several catalog IDs with related recordings. Any future integration would require local corroboration, rate-limit handling, and review of the endpoint's terms for synchronization with visual content.

## Observed transition

On 2026-12-01, passive sampling at approximately 200 ms intervals recorded *Doomsday* as track 2 with a duration of 298.053 seconds. The first observation of *Goodbye To A World* already reported track 12, 328.507 seconds, and position zero. This transition appeared consistent at the sampling resolution. The observation did not capture internal event order or exclude shorter intermediate states. The cause of two durations previously stored for *Doomsday* remains unresolved.

## Validation procedure

1. Begin a new observation when the session or title changes or the duration becomes incompatible. Clear previous lyrics and artwork. Associate any pending correction with its originating observation.
2. Read metadata and a compatible timeline update from the same session. Repeated cached values, elapsed time, and an advancing counter alone cannot establish identity. Preserve intermediate edits across rapid skips.
3. Prefer a confirmed external ID. For desktop playback, compare source, artist, title, album, and edition before using reliable duration to resolve a unique candidate. Preserve ambiguity between compatible editions. Keep identity across pause, resume, and seeks within one track.
4. Test natural transitions, rapid skips, initial pauses, same-title editions, and switches between Spotify and YouTube. Capture metadata and timeline event times before choosing tolerances. Verify that revisiting a track restores the same lyrics and offset without another provider query.

## References

- [Windows media sessions](https://learn.microsoft.com/en-us/uwp/api/windows.media.control.globalsystemmediatransportcontrolssession)
- [Windows content properties](https://learn.microsoft.com/en-us/uwp/api/windows.media.control.globalsystemmediatransportcontrolssessionmediaproperties)
- [Windows media timeline](https://learn.microsoft.com/en-us/uwp/api/windows.media.control.globalsystemmediatransportcontrolssessiontimelineproperties)
- [Spotify current playback](https://developer.spotify.com/documentation/web-api/reference/get-the-users-currently-playing-track)
- [Spotify identifiers](https://developer.spotify.com/documentation/web-api/concepts/spotify-uris-ids)
- [Track relinking](https://developer.spotify.com/documentation/web-api/concepts/track-relinking)
- [Web API rate limits](https://developer.spotify.com/documentation/web-api/concepts/rate-limits)
