"""Import timestamp caches and legacy offsets into the Pi library; default to a dry run."""

import argparse
import hashlib
import json
import math
import re
import sqlite3
import tempfile
from collections import Counter
from contextlib import closing
from itertools import islice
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


def _cache_rows(root, counts):
    for path in sorted((root / "cache").glob("*.json")):
        try:
            payload = json.loads(path.read_bytes())
            if (not re.fullmatch(r"[a-f0-9]{40}\.json", path.name)
                    or entry_from_payload(payload) is None):
                counts["unsupported"] += 1
                continue
            raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        except (ValueError, TypeError, KeyError, OverflowError, OSError):
            counts["invalid"] += 1
            continue
        yield path.name, raw


def _import(root: Path, store: Store) -> dict:
    lyrics, offsets = Counter(), Counter()
    counts = {"cache": lyrics, "offsets": offsets}
    settings_file = root / "settings.json"
    settings = json.loads(settings_file.read_text("utf-8-sig")) if settings_file.exists() else {}
    entries = settings.get("offsets", {})
    if not isinstance(entries, dict):
        raise ValueError("invalid legacy offset map")
    rows = _cache_rows(root, lyrics)
    while batch := list(islice(rows, 64)):
        with store.transaction() as db:
            changed = db.executemany(
                "INSERT OR IGNORE INTO provider_cache(cache_key,payload) VALUES(?,?)",
                batch,
            ).rowcount
        if changed:
            lyrics["imported"] += changed
        if changed < len(batch):
            lyrics["existing"] += len(batch) - changed
    with store.transaction() as db:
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
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--root", type=Path,
                        help="directory with cache/ and settings.json")
    action.add_argument("--assign-offset", metavar="LEGACY_KEY",
                        help="explicitly assign an imported offset to a verified source track")
    parser.add_argument("--to-track", help="target track_id returned by the server")
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--apply", action="store_true", help="commit changes to the database")
    args = parser.parse_args()
    if bool(args.assign_offset) != bool(args.to_track):
        parser.error("--assign-offset and --to-track must be supplied together")
    if args.root is not None:
        result = import_library(args.root, args.db, apply=args.apply)
    else:
        result = assign_offset(args.db, args.assign_offset, args.to_track, apply=args.apply)
    print(json.dumps({"mode": "apply" if args.apply else "dry-run", **result}))


def assign_offset(database: Path, legacy_key: str, track_id: str, *, apply: bool) -> dict:
    """Assignment must be explicit and must never supersede a newer nudge."""
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        legacy = db.execute("SELECT source,offset_ms FROM legacy_offsets WHERE track_key=?",
                            (legacy_key,)).fetchone()
        target = db.execute("SELECT source,revision FROM source_tracks WHERE id=?",
                            (track_id,)).fetchone()
    if not legacy or not target or (legacy[0] and legacy[0] != target[0]):
        raise ValueError("unknown or incompatible legacy key or destination")
    if not apply:
        return {"offset_ms": legacy[1], "destination_revision": target[1]}
    operation = hashlib.sha256(json.dumps([legacy_key, track_id]).encode()).hexdigest()
    status, result = Store(database).set_offset(
        track_id, {"operation_id": operation, "expected_revision": 0, "offset_ms": legacy[1]})
    if status == 409:
        raise ValueError("destination already has an adjustment; original values preserved")
    return result


if __name__ == "__main__":
    main()
