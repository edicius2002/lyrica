"""Evaluate amll-ttml-db coverage, platform indexes, and Spotify ID lookups."""
import sys

import requests

sys.stdout.reconfigure(encoding="utf-8")

GH_API = "https://api.github.com/repos/amll-dev/amll-ttml-db"
RAW = "https://raw.githubusercontent.com/amll-dev/amll-ttml-db/main"
CDN = "https://cdn.jsdelivr.net/gh/amll-dev/amll-ttml-db@main"

# Known Spotify track IDs
SPOTIFY_IDS = {
    "The Weeknd - Blinding Lights": "0VjIjW4GlUZAMYd2vXMi3b",
    "Taylor Swift - Anti-Hero": "0V3wPSX9ygBnCm8psDIegu",
    "Bad Bunny - Monaco": "4MjDJD8cW7iVeWInc2Bdyj",
    "Billie Eilish - BIRDS OF A FEATHER": "6dOtVTDdiauQNBQEDOtlAB",
}


def main():
    print("=== 1. Repository structure ===")
    r = requests.get(f"{GH_API}/contents/", timeout=15)
    if r.status_code == 200:
        dirs = [x["name"] for x in r.json() if x["type"] == "dir"]
        print(f"Directories: {dirs}")
    else:
        print(f"GitHub API: HTTP {r.status_code} (unauthenticated request)")
        dirs = []

    print("\n=== 2. Spotify ID lookup (raw + jsDelivr) ===")
    for name, sid in SPOTIFY_IDS.items():
        hits = []
        for base, label in [(RAW, "raw.github"), (CDN, "jsdelivr")]:
            rr = requests.get(f"{base}/spotify-lyrics/{sid}.ttml", timeout=15)
            hits.append(f"{label}:{rr.status_code}")
            if rr.status_code == 200:
                print(f"  HIT  {name}: {label} ({len(rr.text)} bytes TTML)")
                break
        else:
            print(f"  MISS {name}: {hits}")

    print("\n=== 3. Platform index sizes ===")
    for d in ("spotify-lyrics", "ncm-lyrics", "qq-lyrics", "am-lyrics"):
        rr = requests.get(f"{CDN}/{d}/index.jsonl", timeout=20)
        if rr.status_code == 200:
            n = rr.text.count("\n")
            print(f"  {d}: index.jsonl with ~{n} entries")
        else:
            # Count files using the GitHub API.
            rr2 = requests.get(f"{GH_API}/contents/{d}", timeout=15)
            if rr2.status_code == 200:
                print(f"  {d}: {len(rr2.json())} files (listing capped at 1000)")
            else:
                print(f"  {d}: unavailable (HTTP {rr.status_code}/{rr2.status_code})")


if __name__ == "__main__":
    main()
