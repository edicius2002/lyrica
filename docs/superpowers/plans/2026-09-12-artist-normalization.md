# Artist normalization implementation record

Completed on 2026-09-14. This record summarizes the [design](../specs/2026-09-12-artist-normalization-design.md) and [channel naming research](../../../research/ARTIST_CHANNEL_SUFFIXES.md).

## Implementation sequence

| Component | Implementation and regression coverage |
| --- | --- |
| Artist policy | `src/lyrica/artist_names.py` normalizes whitespace and recognized suffixes, records provenance, and compares whole credits. Cases include BTS, U2, Queen, Topic, empty bodies, Unicode spaces, supported dashes, and legitimate internal labels. |
| Search candidates | `metadata.py` and `sessions/base.py` carry the original title, channel credit, normalized artist, and comparison mode. Structural readings and suffix alternatives use a bounded order. Compatibility adapters preserve earlier tuples. |
| Providers | `providers/identity.py` delegates artist checks to the shared policy. LRCLIB, community TTML, NetEase, and Musixmatch retain their title and timing criteria. `Lyrics` stores the confirmed identity separately from the query. |
| Provider selection and persistence | `providers/__init__.py` and the cache preserve provenance, isolate Vevo entries, reuse clean Topic keys, and maintain compatibility with historical records. Generic alternatives cannot displace a resolved primary reading. |
| Artwork and presentation | `artwork.py` revalidates catalog matches. The overlay displays compatible returned names and falls back to normalized metadata. It preserves session bindings, corrections, and the original playback identity. |
| Integration | End-to-end tests cover lyrics, artwork, cache reuse, title-derived readings, short names, partial-name rejection, contributor credits, and legacy records. |

## Verification

The diagnostic subset contained 172 passing tests. The implementation baseline recorded 1,011 passes and one skip. Final verification recorded 1,113 passes and one skip in 46.49 seconds. Ruff reported no errors in the modified code and tests.

Review identified two additional regressions. A repeated Topic prefix could remain in a title, and NetEase could overvalue partial contributor matches. Both received corrections. Existing positional fields in `Lyrics` retained their order, and the track-switch test fixture was updated for the snapshot interface.

Validation used offline fixtures. The changes preserved session selection, offsets, duration checks, edition and remaster rules, timing precision, and vocal layers. Historical artwork without metadata was left in place. The implementation did not migrate existing user files.

## Reproduction

Run the full offline suite from the repository root with development dependencies installed.

```powershell
python -m pytest -q
ruff check .
```

[Original implementation checklist](https://github.com/edicius2002/lyrica/blob/7a80cf797ad1e671be32d7b8e63c35765b4cfff6/docs/superpowers/plans/2026-09-12-artist-normalization.md)
