"""按对局 ID 合并个人战绩，自动结算保留已有校正，手工导入可覆盖。"""

import json
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import closing, contextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from math import isfinite
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Self

from ..config import BANDS, DB_PATH, PROJECT_ROOT, validate_export_path
from ..models import LivePlayerState, PersonalMatchRecord


# 保留原始时区，另存统一的排序时间。无时区的对局时间按本机时间解释。
# 从快照派生英雄和单场 KDA，保证筛选、聚合与展示用的是同一份数据。
_SCHEMA = """
CREATE TABLE IF NOT EXISTS matches (
    match_id TEXT PRIMARY KEY NOT NULL,
    played_at TEXT NOT NULL,
    played_utc TEXT NOT NULL,
    patch TEXT NOT NULL,
    player TEXT NOT NULL,
    won INTEGER NOT NULL,
    duration_seconds INTEGER NOT NULL,
    band TEXT NOT NULL,
    notes TEXT NOT NULL,
    hero_id INTEGER AS (json_extract(player, '$.hero_id')),
    kda REAL AS ((json_extract(player, '$.kills') + json_extract(player, '$.assists'))
                 * 1.0 / max(1, json_extract(player, '$.deaths')))
);
CREATE INDEX IF NOT EXISTS matches_time ON matches(played_utc DESC, match_id DESC);
CREATE INDEX IF NOT EXISTS matches_hero ON matches(hero_id, played_utc DESC, match_id DESC);
"""

_INSERT = """
INSERT INTO matches(match_id, played_at, played_utc, patch, player, won, duration_seconds, band, notes)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
"""
_INSERT_IF_ABSENT = _INSERT + "ON CONFLICT(match_id) DO NOTHING"
_UPSERT = _INSERT + """
ON CONFLICT(match_id) DO UPDATE SET
    played_at = excluded.played_at, played_utc = excluded.played_utc, patch = excluded.patch,
    player = excluded.player, won = excluded.won, duration_seconds = excluded.duration_seconds,
    band = excluded.band, notes = excluded.notes
"""


def _augment_ids(ids: Iterable[int]) -> tuple[int, ...]:
    values = tuple(ids)
    if any(type(n) is not int or n <= 0 for n in values):
        raise ValueError("海克斯 ID 必须为正整数")
    return tuple(dict.fromkeys(values))


def local_played_at(played_at: datetime) -> datetime:
    """验证 UTC 和本机时间都可表示，避免导入后在 Windows 上打开历史页时溢出。"""
    if not isinstance(played_at, datetime):
        raise ValueError("对局时间无效")
    try:
        utc = played_at.astimezone(UTC)
        if utc.year < 1601:  # Windows FILETIME 的起点，跨平台导入时使用同一限制。
            raise OverflowError
        return utc.astimezone()
    except (OSError, OverflowError, ValueError) as exc:
        raise ValueError("对局时间超出本机时区可表示的范围") from exc


def _values(record: PersonalMatchRecord) -> tuple:
    p = record.player
    if (not isinstance(record.match_id, str) or not record.match_id.strip()
            or not isinstance(record.patch, str) or not isinstance(record.notes, str)
            or record.band not in BANDS or type(record.won) is not bool
            or type(p.hero_id) is not int or p.hero_id <= 0
            or type(p.is_dead) is not bool or not isinstance(p.summoner_name, str)
            or type(p.respawn_timer) not in (float, int) or not isfinite(p.respawn_timer)
            or p.respawn_timer < 0):
        raise ValueError("对局或玩家信息无效")
    counts = (p.level, p.kills, p.deaths, p.assists, record.duration_seconds, *p.item_ids)
    if any(type(n) is not int or n < 0 for n in counts):
        raise ValueError("等级、战绩、时长及装备 ID 必须为非负整数")
    player = asdict(p)
    player["augment_ids"] = _augment_ids(p.augment_ids)
    played_utc = local_played_at(record.played_at).astimezone(UTC)
    return (
        record.match_id, record.played_at.isoformat(), played_utc.isoformat(),
        record.patch, json.dumps(player, ensure_ascii=False, allow_nan=False), record.won,
        record.duration_seconds, record.band, record.notes,
    )


def _record(data: dict) -> PersonalMatchRecord:
    player = data.pop("player")
    if not isinstance(player, dict):
        raise ValueError("玩家信息无效")
    for key in ("item_ids", "augment_ids"):
        ids = player.get(key, [])
        if not isinstance(ids, list):
            raise ValueError("装备或海克斯列表无效")
        player[key] = tuple(ids)
    return PersonalMatchRecord(played_at=datetime.fromisoformat(data.pop("played_at")),
                               player=LivePlayerState(**player), **data)


def _from_row(row: sqlite3.Row) -> PersonalMatchRecord:
    return _record(dict(match_id=row["match_id"], played_at=row["played_at"], patch=row["patch"],
                        player=json.loads(row["player"]), won=bool(row["won"]),
                        duration_seconds=row["duration_seconds"], band=row["band"], notes=row["notes"]))


class MatchStore:
    """文件库每次操作独立连接，便于轮询线程和界面共享。内存库在退出上下文时关闭。"""

    def __init__(self, db_path: Path | str = DB_PATH):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._memory = sqlite3.connect(":memory:") if str(db_path) == ":memory:" else None
        if self._memory is None and self.db_path.exists():
            # 启用 WAL 和建表可能改写文件。先以只读方式发现损坏，保留原库供恢复。
            uri = self.db_path.resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True)) as db:
                if db.execute("PRAGMA quick_check(1)").fetchone() != ("ok",):
                    raise sqlite3.DatabaseError("战绩库完整性检查失败")
                if db.execute("SELECT 1 FROM sqlite_schema WHERE name = 'matches'").fetchone():
                    # quick_check 不检查应用所需的列。表结构异常也必须在改写日志模式前发现。
                    db.execute("""
                        SELECT match_id, played_at, played_utc, patch, player, won,
                               duration_seconds, band, notes, hero_id, kda FROM matches LIMIT 0
                    """)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(_SCHEMA)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        db = self._memory or sqlite3.connect(self.db_path)
        try:
            db.row_factory = sqlite3.Row
            with db:
                yield db
        finally:
            if self._memory is None:
                db.close()

    def close(self) -> None:
        if self._memory is not None:
            self._memory.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def upsert_match(self, record: PersonalMatchRecord) -> None:
        with self._connect() as db:
            db.execute(_UPSERT, _values(record))

    def insert_if_absent(self, record: PersonalMatchRecord) -> bool:
        """自动结算与手工修改并发时，已有对局保持原样。"""
        with self._connect() as db:
            return db.execute(_INSERT_IF_ABSENT, _values(record)).rowcount > 0

    def update_match_augments(self, match_id: str, augment_ids: Iterable[int],
                              notes: str | None = None) -> bool:
        """按选择顺序去重。省略备注时保留原文，传入空字符串可清空。"""
        with self._connect() as db:
            result = db.execute("""
                UPDATE matches SET player = json_set(player, '$.augment_ids', json(?)),
                                   notes = coalesce(?, notes) WHERE match_id = ?
            """, (json.dumps(_augment_ids(augment_ids)), notes, match_id))
            return result.rowcount > 0

    def delete_match(self, match_id: str) -> bool:
        with self._connect() as db:
            return db.execute("DELETE FROM matches WHERE match_id = ?", (match_id,)).rowcount > 0

    def get_match(self, match_id: str) -> PersonalMatchRecord | None:
        with self._connect() as db:
            row = db.execute("SELECT * FROM matches WHERE match_id = ?", (match_id,)).fetchone()
            return _from_row(row) if row else None

    def list_matches(self, limit: int | None = 50, hero_id: int | None = None,
                     won: bool | None = None) -> list[PersonalMatchRecord]:
        """按时间倒序。limit 为 None 时读取全部匹配记录。"""
        filters = {k: v for k, v in (("hero_id", hero_id), ("won", won)) if v is not None}
        sql = "SELECT * FROM matches"
        if filters:
            sql += " WHERE " + " AND ".join(f"{k} = ?" for k in filters)
        sql += " ORDER BY played_utc DESC, match_id DESC LIMIT ?"
        with self._connect() as db:
            return [_from_row(row) for row in db.execute(sql, (*filters.values(), -1 if limit is None else limit))]

    def get_overview_stats(self) -> dict[str, int | float]:
        """胜率取 0 到 1，近期取最近 20 场，KDA 为逐场 (击杀 + 助攻) / max(死亡, 1) 的均值。"""
        with self._connect() as db:
            return dict(db.execute("""
                SELECT count(*) AS games, coalesce(sum(won), 0) AS wins,
                       coalesce(avg(won), 0.0) AS win_rate, coalesce(avg(kda), 0.0) AS avg_kda,
                       coalesce((SELECT avg(won) FROM (
                           SELECT won FROM matches ORDER BY played_utc DESC, match_id DESC LIMIT 20
                       )), 0.0) AS recent_win_rate
                FROM matches
            """).fetchone())

    def get_hero_stats(self) -> list[dict[str, int | float]]:
        with self._connect() as db:
            return [dict(row) for row in db.execute("""
                SELECT hero_id, count(*) AS games, sum(won) AS wins, avg(won) AS win_rate,
                       avg(kda) AS avg_kda
                FROM matches GROUP BY hero_id ORDER BY games DESC, win_rate DESC, hero_id
            """)]

    def get_augment_stats(self) -> list[dict[str, int | float]]:
        with self._connect() as db:
            return [dict(row) for row in db.execute("""
                SELECT aug.value AS augment_id, count(*) AS games, sum(won) AS wins, avg(won) AS win_rate
                FROM matches, json_each(player, '$.augment_ids') AS aug
                GROUP BY aug.value ORDER BY games DESC, win_rate DESC, augment_id
            """)]

    def export_json(self, path: Path | str) -> Path:
        """导出全部对局，成功后再原子替换旧文件。"""
        target = Path(path)
        root = PROJECT_ROOT
        if self._memory is None:
            db = self.db_path.resolve()
            if target.resolve() in (db, *(db.with_name(db.name + s) for s in ("-wal", "-shm", "-journal"))):
                raise ValueError("导出路径不能覆盖战绩库")
            root = db.parent.parent if db.parent.name.casefold() == "data" else db.parent
        validate_export_path(target, root)
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = NamedTemporaryFile("w", encoding="utf-8", dir=target.parent, delete=False)
        try:
            with temp:
                json.dump([asdict(r) for r in self.list_matches(None)], temp, default=datetime.isoformat,
                          indent=2, ensure_ascii=False, allow_nan=False)
                temp.write("\n")
            Path(temp.name).replace(target)
        finally:
            Path(temp.name).unlink(missing_ok=True)
        return target

    def import_json(self, path: Path | str) -> int:
        """整批合并，任一条无效则全部回滚。返回处理的记录数。"""
        rows = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        if not isinstance(rows, list):
            raise ValueError("战绩文件应为对局数组")
        with self._connect() as db:
            for index, row in enumerate(rows, 1):
                try:
                    if not isinstance(row, dict):
                        raise ValueError("对局记录应为对象")
                    db.execute(_UPSERT, _values(_record(row)))
                except (KeyError, TypeError, ValueError, OverflowError) as exc:
                    raise ValueError(f"第 {index} 条战绩无效") from exc
        return len(rows)
