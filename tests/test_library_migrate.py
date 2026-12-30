import json
from contextlib import closing
from sqlite3 import connect

import pytest

from lyrica.library.contract import source_track_key
from lyrica.library.migrate import assign_offset, import_library
from lyrica.library.store import Store


def test_migration_is_repeatable_and_never_guesses_a_chrome_source(tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    legacy = {"v": 11, "asked": ["lrclib"], "miss": True}
    p = cache / ("a" * 40 + ".json")
    p.write_text(json.dumps(legacy), encoding="utf-8")
    (cache / ("b" * 40 + ".json")).write_text('{"v": 4}', encoding="utf-8")
    (tmp_path / "settings.json").write_text(json.dumps({"offsets": {
        "Spotify.exe|Artist|Track": -0.25, "Chrome.UserData.Profile3|Artist|Track": 92.5,
    }}), encoding="utf-8")
    db = tmp_path / "library.sqlite3"
    preview = import_library(tmp_path, db)
    assert preview["cache"] == {"imported": 1, "unsupported": 1}
    assert preview["offsets"] == {"imported": 2, "unattributed": 1}
    assert not db.exists()
    assert import_library(tmp_path, db, apply=True) == preview
    with closing(connect(db)) as connection:
        assert sorted(connection.execute("SELECT source,offset_ms FROM legacy_offsets")) == [
            ("", 92_500), ("spotify", -250),
        ]
        connection.execute("UPDATE legacy_offsets SET offset_ms=-500 WHERE source='spotify'")
        connection.commit()
    repeat = import_library(tmp_path, db)
    assert repeat["cache"]["existing"] == 1
    assert repeat["offsets"]["existing"] == 2
    assert import_library(tmp_path, db, apply=True) == repeat
    with closing(connect(db)) as connection:
        assert connection.execute(
            "SELECT offset_ms FROM legacy_offsets WHERE source='spotify'").fetchone() == (-500,)

    store = Store(db)
    item = dict(source="youtube", external_id="dQw4w9WgXcQ", app="Chrome", artist="Artist",
                title="Track", duration=180, album="")
    store.register(item)
    dest = source_track_key(item)
    legacy = "Chrome.UserData.Profile3|Artist|Track"
    assert store.get_offset(dest)["offset_ms"] == 0
    assert assign_offset(db, legacy, dest, apply=False)["destination_revision"] == 0
    assert assign_offset(db, legacy, dest, apply=True)["offset_ms"] == 92_500
    assert assign_offset(db, legacy, dest, apply=True)["revision"] == 1
    with pytest.raises(ValueError, match="incompatible"):
        assign_offset(db, "Spotify.exe|Artist|Track", dest, apply=True)
