# DJ display states

The overlay retains one panel throughout a set. The track title and artist identify the current recording. A separate line preserves the set name and elapsed video time. The status indicates the evidence supporting the track credit.

```mermaid
flowchart TD
    A[YouTube DJ set] --> B[Finding track]
    B -->|Timed entry| C[From tracklist]
    B -->|No usable entry| D[Unidentified]
    C -->|Two compatible audio matches| E[Audio confirmed]
    D -->|Two compatible audio matches| E
    B -->|Known interval| F[Saved match]
    C --> G{Synchronized lyrics available?}
    E --> G
    F --> G
    G -->|Yes| H[Expanded panel with timing offset]
    G -->|No| I[Compact card with lyric status]
```

## Example sequence

Focus Lyrica and press `Ctrl` + `D` to run the local demonstration.

| Elapsed time | Display | Verification |
| --- | --- | --- |
| 0–3 s | Finding track | The card shows the set while the track is unknown. |
| 3–9 s | Reparations by Yak | The tracklist label and set clock remain visible. |
| 9–11 s | First Light by Vera Sur | The fictional recording displays an audio confirmation. |
| 11–22 s | Synchronized lyrics | The panel expands upward and the active words follow the demonstration clock. |

The demonstration uses simulated confirmation and generated cover art. It does not contact recognition services. See [DJ controls](dj-sets.md) for live operation and the [original design studies](https://github.com/edicius2002/lyrica/tree/7a80cf797ad1e671be32d7b8e63c35765b4cfff6/docs/prototipos-dj) for historical concepts.
