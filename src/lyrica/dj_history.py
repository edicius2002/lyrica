"""Short-lived, verified recording clocks. Never store audio or fingerprints."""
import json
import logging
import os
import re
import tempfile
import time
from pathlib import Path

from lyrica import config
from lyrica.browser_source import Recognition, _recognition

logger = logging.getLogger(__name__)
TTL = 30 * 86400
MAX_PAIRS = 384


def _read(path, video, duration, now):
    if not path.is_file() or path.stat().st_size > 1_000_000:
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if (not isinstance(data, dict) or data.get("video") != video
                or data.get("seconds") != round(duration)
                or not isinstance(data.get("pairs"), list)):
            return []
        pairs = []
        for row in data["pairs"][-MAX_PAIRS:]:
            if not isinstance(row, dict):
                continue
            saved, item = row.get("saved"), row.get("hit")
            if (type(saved) is not int or not now - TTL < saved <= now
                    or not isinstance(item, dict) or "first" not in item):
                continue
            at = item.get("at")
            if type(at) not in (float, int) or not 0 <= at < duration:
                continue
            try:
                hit = _recognition(item, "youtube", video, at)
            except ValueError:
                continue
            pairs.append((saved, hit))
        return pairs
    except (ValueError, RecursionError):
        return []


def _save(path, video, duration, pairs):
    rows = [{"saved": saved, "hit": {"artist": h.artist, "title": h.title,
             "at": h.at, "offset": h.offset, "first": h.first}} for saved, h in pairs]
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        name = Path(tmp.name)
    try:
        name.write_text(json.dumps({"video": video, "seconds": round(duration), "pairs": rows},
                                   ensure_ascii=False), encoding="utf-8")
        name.replace(path)
    finally:
        name.unlink(missing_ok=True)


def history(video: str, duration: float, hit: Recognition | None = None):
    """Run on a serial disk worker. New evidence supersedes contradictory overlaps."""
    if (os.getenv("LYRICA_DJ_HISTORY") == "0" or not re.fullmatch(r"[\w-]{11}", video)
            or not 0 < duration < 86400):
        return []
    now = int(time.time())
    path = config.cache_root() / "dj" / f"{video}.heard.json"
    try:
        pairs = _read(path, video, duration, now)
        if hit and hit.first and not hit.candidate and hit.at < duration:
            start = hit.first[0]
            pairs = [(saved, old) for saved, old in pairs
                     if old.at + 10 <= start or old.first[0] >= hit.at + 10 or (
                         (old.artist, old.title) == (hit.artist, hit.title)
                         and old.at != hit.at and abs(old.offset - hit.offset -
                                                     (old.at - hit.at)) < 4)]
            pairs.append((now, hit))
            pairs = pairs[-MAX_PAIRS:]
            _save(path, video, duration, pairs)
        elif not pairs and path.exists() and path.stat().st_mtime <= now - TTL:
            path.unlink(missing_ok=True)
        return [item for _, item in reversed(pairs)]
    except OSError:
        logger.debug("DJ history unavailable", exc_info=True)
        return []
