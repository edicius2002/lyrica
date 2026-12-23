# Artist normalization design

This design defines how a playback credit becomes a search candidate and which evidence can establish a display name. The [identity and cache contract](../../song-identity-sessions-cache.md) describes integration with playback and persistence.

## Scope

The artist policy applies to lyric queries, artwork searches, and presentation. Preserve the original playback identity for session binding, offsets, and seeking. Keep the existing duration rules, title qualifiers, provider ranking, backing vocals, and line and word timing.

Global replacement of channel suffixes can damage legitimate artist names. Independent rules in each provider can yield conflicting credits. A shared policy records the original artist and the transformation used for each reading. The provider can then validate the returned name under the appropriate rule.

## Channel names

### Topic

Normalize surrounding and repeated whitespace. Strip one complete terminal Topic label only when its separator and nonempty name meet the supported format. Handle case and supported dash variants consistently regardless of artist length. `BTS - Topic` and `Queen - Topic` become BTS and Queen. Preserve Topic itself, Hot Topic, and Artist-Topic. `Topic - Topic` resolves to Topic.

The initial implementation recognizes the English suffix. Localized values including `Tema`, `Thema`, `Sujet`, and `トピック` remain test inputs until playback evidence supports them. Preserve internal hyphens and meaningful name components.

### Vevo and other labels

A browser application permits channel-name alternatives without proving the active domain. A complete terminal VEVO suffix may be attached or separated by spaces or a dash. Require a nonempty body. Preserve a standalone VEVO name.

For `ArtistOfficialVEVO` or `ArtistMusicVEVO`, try the body without VEVO before the shorter artist alternative. Record `vevo` provenance. Avoid recursive removal of other prefixes, numbers, or words. Only this provenance permits comparison of whole names with spaces removed.

A separated terminal Official, Oficial, TV, Channel, Canal, YouTube, Productions, or Producciones can generate one low-priority alternative. Supported contexts include a separate word, a dash, parentheses, and brackets. Preserve unqualified Music, Records, DJ, MC, Band, Live, and Remix. Only a compatible returned credit can promote a tentative channel reading to a display name.

## Candidate ordering

Each candidate retains the queried and original artist, applied rule, search title, and original title for that interpretation. Keep the title-derived artist distinct from the channel.

1. Use the primary normalized credit and remove a matching artist prefix from the title.
2. Consider an explicit browser title in the form `Artist - Title` if distinct.
3. Generate applicable Vevo readings.
4. Preserve distinct compatibility readings.
5. Evaluate lower-confidence generic suffix alternatives only when stronger candidates cannot supply the requested asset.

Allow up to three structural readings and three additional suffix readings per snapshot. Deduplicate by artist, title, and comparison mode. Preserve edition evidence and prioritize specific credits extracted from the title.

## Shared comparison policy

`artist_names.py` distinguishes `unknown`, `exact`, `credit`, `channel_alias`, and `mismatch`. Normalize case, accents, punctuation, and repeated spaces. Compare complete names or supported complete contributor credits. Queen and Queensryche are distinct. A Vevo-derived BillieEilish can match Billie Eilish. An arbitrary compact string does not grant that exception.

Missing artists and collective credits such as Various Artists or Varios Artistas retain unknown status. Require a specific title or catalog credit to establish the performer. Existing contributor parsing has limits for group names that contain separators. Resolving those cases requires structured credits.

Preserve provider title and duration weights and thresholds. A known incompatible artist vetoes a match. Missing information contributes no artist score.

## Display identity

`Lyrics.queried` stores the query. An optional `Lyrics.resolved` pair stores a compatible, noncollective artist and title returned by the provider. `source` identifies the lyric source. Hybrid results inherit the primary lyric identity.

Prefer a compatible artwork catalog credit, then resolved lyric metadata, a successful safe query, and the normalized snapshot. Revalidate cached Apple matches with the same artist requirement. A title or album match cannot override an incompatible artist. Discogs search results lack equivalent structured artist evidence and retain their own checks. Player thumbnails remain available as a fallback.

## Persistence and acceptance

Cache format v12 adds a validated optional resolved pair. Older v10–v12 records without it remain readable. Keep positional arguments compatible and support earlier tuple candidates. Topic lookups reuse clean keys. A negative result under the original channel name must leave the clean lookup available.

Use `artist-mode:vevo` for Vevo-specific lyric, artwork, and match entries. Isolate both positive and negative results from ordinary queries. Preserve historical files and avoid inferring returned credits from query-only data.

Regression coverage includes short and long names, repeated suffixes, compact aliases, contributor mismatches, title versions, artwork, legacy records, and stable playback identity. See the [implementation record](../plans/2026-09-12-artist-normalization.md).
