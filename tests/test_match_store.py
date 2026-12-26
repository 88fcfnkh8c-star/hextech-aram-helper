"""个人战绩写入、统计、备份与故障回滚。"""

import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone

import pytest

from hextech_aram.models import LivePlayerState, PersonalMatchRecord
from hextech_aram.storage.match_store import MatchStore


@pytest.fixture
def match():
    player = LivePlayerState(22, level=16, item_ids=(3031, 3006), augment_ids=(1002, 3081),
                             kills=5, deaths=2, assists=10, is_dead=True, respawn_timer=3.5,
                             summoner_name="召唤师甲")
    return PersonalMatchRecord("国服-1", datetime(2026, 12, 26, 19, tzinfo=timezone(timedelta(hours=8))),
                               "16.24", player, True, 915, "mid", "打满三件")


def test_create_wal_empty_and_reopen(tmp_path, match):
    path = tmp_path / "个人" / "战绩.db"
    store = MatchStore(path)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert db.execute("SELECT count(*) FROM matches").fetchone() == (0,)
    assert store.get_overview_stats() == dict(games=0, wins=0, win_rate=0, avg_kda=0, recent_win_rate=0)
    assert store.get_hero_stats() == store.get_augment_stats() == []
    store.upsert_match(match)
    assert MatchStore(path).list_matches() == [match]
    # Windows 上遗留的 SQLite 文件句柄会阻止重命名。
    path.rename(path.with_name("已关闭.db"))


def test_upsert_edit_and_delete(tmp_path, match):
    store = MatchStore(tmp_path / "matches.db")
    store.upsert_match(match)
    corrected = replace(match, won=False, player=LivePlayerState(1, kills=3), notes="更正")
    store.upsert_match(corrected)
    assert store.list_matches() == [corrected]
    assert store.get_hero_stats() == [dict(hero_id=1, games=1, wins=0, win_rate=0, avg_kda=3)]
    assert store.get_augment_stats() == []
    assert store.update_match_augments(match.match_id, [3081, 1002, 3081])
    edited = store.get_match(match.match_id)
    assert edited.notes == "更正" and edited.player.augment_ids == (3081, 1002)
    assert store.update_match_augments(match.match_id, [1002], notes="已确认")
    assert store.get_match(match.match_id).notes == "已确认"
    assert store.update_match_augments(match.match_id, [], notes="")
    assert store.get_match(match.match_id) == replace(corrected, notes="")
    assert store.delete_match(match.match_id)
    assert store.get_match(match.match_id) is None
    assert not store.delete_match(match.match_id)
    assert not store.update_match_augments(match.match_id, [1002])


def test_auto_insert_preserves_manual_corrections(tmp_path, match):
    path = tmp_path / "matches.db"
    monitor, editor = MatchStore(path), MatchStore(path)
    assert monitor.insert_if_absent(match)
    assert editor.update_match_augments(match.match_id, [1002], notes="手动校正")
    assert not monitor.insert_if_absent(replace(match, won=False, notes=""))
    corrected = replace(match, player=replace(match.player, augment_ids=(1002,)), notes="手动校正")
    assert monitor.get_match(match.match_id) == corrected
    assert monitor.update_match_augments(match.match_id, [3081])
    assert editor.get_match(match.match_id) == replace(corrected, player=replace(match.player, augment_ids=(3081,)))


@pytest.mark.parametrize("iso", ["0001-01-01", "0001-01-01T00:00:00+00:00"])
def test_unrepresentable_local_time_rejected_and_import_rolled_back(tmp_path, match, iso):
    store = MatchStore(tmp_path / "personal.db")
    bad = replace(match, played_at=datetime.fromisoformat(iso))
    for write in (store.upsert_match, store.insert_if_absent):
        with pytest.raises(ValueError, match="对局时间"):
            write(bad)
    assert not store.list_matches()
    store.upsert_match(match)
    path = store.export_json(tmp_path / "备份.json")
    row, = json.loads(path.read_text(encoding="utf-8"))
    rows = [dict(row, notes="覆盖"), dict(row, match_id="新对局", played_at=iso)]
    path.write_text(json.dumps(rows), encoding="utf-8")
    with pytest.raises(ValueError, match="第 2 条"):
        store.import_json(path)
    assert store.list_matches() == [match]


def test_legacy_invalid_time_still_displays_iso(tmp_path, match):
    from hextech_aram.ui.views.history_view import _format_played_at

    path = tmp_path / "old.db"
    store = MatchStore(path)
    store.upsert_match(match)
    assert _format_played_at(match.played_at) == match.played_at.astimezone().strftime("%Y-%m-%d %H:%M")
    raw = "0001-01-01T00:00:00+00:00"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("UPDATE matches SET played_at = ?", (raw,))
    record, = MatchStore(path).list_matches()
    assert _format_played_at(record.played_at) == raw


@pytest.mark.parametrize("damaged_schema", [False, True])
def test_corrupt_database_unchanged(tmp_path, damaged_schema):
    path = tmp_path / "损坏的战绩.db"
    if damaged_schema:
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE matches(match_id TEXT)")
    else:
        path.write_bytes(b"not a database" * 100)
    content = path.read_bytes()
    with pytest.raises(sqlite3.DatabaseError):
        MatchStore(path)
    assert path.read_bytes() == content
    assert list(tmp_path.iterdir()) == [path]


def test_filter_sort_and_statistics(tmp_path, match):
    store = MatchStore(tmp_path / "matches.db")
    second = replace(match, match_id="国服-2", played_at=datetime(2026, 12, 26, 12, tzinfo=UTC),
                     won=False, player=LivePlayerState(22, augment_ids=(1002, 1002), kills=3, assists=2))
    third = replace(match, match_id="国服-3", played_at=match.played_at + timedelta(hours=2),
                    player=LivePlayerState(1, augment_ids=(3081,), kills=1, deaths=2, assists=4))
    for row in [third, second, match]:
        store.upsert_match(row)
    assert [r.match_id for r in store.list_matches()] == ["国服-3", "国服-2", "国服-1"]
    assert store.list_matches(limit=1, won=True) == [third]
    assert store.list_matches(hero_id=22, won=True) == [match]
    assert store.list_matches(hero_id=1, won=False) == store.list_matches(limit=0) == []
    assert store.list_matches(won=False)[0].player.augment_ids == (1002,)
    assert store.get_overview_stats() == dict(games=3, wins=2, win_rate=2 / 3,
                                              recent_win_rate=2 / 3, avg_kda=5)
    assert store.get_hero_stats() == [
        dict(hero_id=22, games=2, wins=1, win_rate=0.5, avg_kda=6.25),
        dict(hero_id=1, games=1, wins=1, win_rate=1, avg_kda=2.5),
    ]
    assert store.get_augment_stats() == [
        dict(augment_id=3081, games=2, wins=2, win_rate=1),
        dict(augment_id=1002, games=2, wins=1, win_rate=0.5),
    ]


def test_recent_twenty_and_full_backup(tmp_path, match):
    store = MatchStore(tmp_path / "original.db")
    for n in reversed(range(51)):
        store.upsert_match(replace(match, match_id=str(n), won=n < 36,
                                   played_at=datetime(2026, 1, 1) + timedelta(hours=n)))
    assert len(store.list_matches()) == 50
    stats = store.get_overview_stats()
    assert stats["win_rate"] == pytest.approx(36 / 51)
    assert stats["recent_win_rate"] == pytest.approx(5 / 20)
    path = store.export_json(tmp_path / "备份" / "个人战绩.json")
    assert "召唤师甲" in path.read_text(encoding="utf-8")
    with MatchStore(":memory:") as other:
        assert other.import_json(path) == 51
        other.import_json(path)
        assert other.list_matches(None) == store.list_matches(None)


def test_import_rollback_and_protect_database(tmp_path, match):
    store = MatchStore(tmp_path / "matches.db")
    store.upsert_match(match)
    with pytest.raises(ValueError, match="覆盖战绩库"):
        store.export_json(store.db_path)
    path = store.export_json(tmp_path / "战绩.json")
    row, = json.loads(path.read_text(encoding="utf-8"))
    broken = [dict(row, won=False), dict(row, match_id="新增"), dict(row, won="false")]
    path.write_text(json.dumps(broken, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="第 3 条"):
        store.import_json(path)
    assert store.list_matches() == [match]


@pytest.mark.parametrize("relative", [
    "data/personal.db", "settings.json", "data/fallback/meta.json", "src/hextech_aram/config.py",
])
def test_export_protects_project_files(tmp_path, relative):
    store = MatchStore(tmp_path / "data" / "custom.db")
    target = tmp_path / relative
    target.parent.mkdir(exist_ok=True, parents=True)
    target.write_bytes(b"original")
    with pytest.raises(ValueError, match="覆盖"):
        store.export_json(target)
    assert target.read_bytes() == b"original"
