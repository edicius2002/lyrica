"""Import timestamp caches and legacy offsets into the Pi library; default to a dry run."""

import argparse
import json
import math
import re
import sqlite3
import tempfile
from collections import Counter
from contextlib import closing
from pathlib import Path

from lyrica import config
from lyrica.library.contract import is_spotify_app
from lyrica.library.store import Store
from lyrica.providers.cache import entry_from_payload


def import_library(root: Path, database: Path, *, apply: bool = False) -> dict:
    if not root.is_dir() or not ((root / "cache").is_dir() or (root / "settings.json").is_file()):
        raise ValueError("no Lyrica cache or settings in the requested directory")
    if apply:
        return _import(root, Store(database))
    with tempfile.TemporaryDirectory() as temporary:
        scratch = Path(temporary) / "preview.sqlite3"
        if database.is_file():
            uri = database.resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True)) as source, closing(
                sqlite3.connect(scratch)
            ) as preview:
                source.backup(preview)
        return _import(root, Store(scratch))


def _import(root: Path, store: Store) -> dict:
    lyrics, offsets = Counter(), Counter()
    counts = {"cache": lyrics, "offsets": offsets}
    settings_file = root / "settings.json"
    settings = json.loads(settings_file.read_text("utf-8-sig")) if settings_file.exists() else {}
    entries = settings.get("offsets", {})
    if not isinstance(entries, dict):
        raise ValueError("invalid legacy offset map")
    with store.transaction() as db:
        for path in sorted((root / "cache").glob("*.json")):
            try:
                payload = json.loads(path.read_bytes())
                if (not re.fullmatch(r"[a-f0-9]{40}\.json", path.name)
                        or entry_from_payload(payload) is None):
                    lyrics["unsupported"] += 1
                    continue
                raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"),
                                 allow_nan=False)
            except (ValueError, TypeError, KeyError, OverflowError, OSError):
                lyrics["invalid"] += 1
                continue
            changed = db.execute(
                "INSERT OR IGNORE INTO provider_cache(cache_key,payload) VALUES(?,?)",
                (path.name, raw),
            ).rowcount
            lyrics["imported" if changed else "existing"] += 1
        for key, value in entries.items():
            if (len(key.split("|", 2)) != 3 or type(value) not in (int, float)
                    or not -config.OFFSET_LIMIT_S <= value <= config.OFFSET_LIMIT_S
                    or not math.isfinite(value)):
                offsets["invalid"] += 1
                continue
            source = "spotify" if is_spotify_app(key.partition("|")[0]) else ""
            changed = db.execute(
                "INSERT OR IGNORE INTO legacy_offsets(track_key,source,offset_ms) VALUES(?,?,?)",
                (key, source, round(value * 1000)),
            ).rowcount
            offsets["imported" if changed else "existing"] += 1
            if not source:
                offsets["unattributed"] += 1
    return {group: dict(count) for group, count in counts.items()}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True,
                        help="directory with cache/ and settings.json")
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--apply", action="store_true", help="commit changes to the database")
    args = parser.parse_args()
    print(json.dumps({"mode": "apply" if args.apply else "dry-run",
                      **import_library(args.root, args.db, apply=args.apply)}))


if __name__ == "__main__":
    main()
