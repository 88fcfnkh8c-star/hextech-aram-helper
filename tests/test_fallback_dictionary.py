"""16.24 离线词库与榜单分离，重建测试不依赖本机缓存。"""

import json
from pathlib import Path
from shutil import copytree

import pytest

from hextech_aram.config import ARAMHEX_LICENSE, ARAMHEX_LICENSE_URL, ARAMHEX_SOURCE, FALLBACK_DIR
from hextech_aram.data.loader import _extra_augment_names, load_bundle, prepare_snapshot
from hextech_aram.data.snapshot import ALL_FILES, decode_files
from hextech_aram.ocr.augment_matcher import normalize_text

CHERRY = "static/cherry-augments.json"
MISSING_PING = {"id": 1424, "augmentNameId": "ARAM_MissingPingAugment", "nameTRA": "？？？"}


def test_offline_dictionary_keeps_all_titles_and_only_tracked_statistics():
    docs = decode_files({name: (FALLBACK_DIR / name).read_bytes() for name in ALL_FILES})
    snapshot = prepare_snapshot(docs, is_fallback=True)
    tracked = snapshot.bundle.augments
    full = [row for row in docs[CHERRY] if row["id"] in tracked]
    extras = [row for row in docs[CHERRY] if row["id"] not in tracked]
    assert len(tracked) == len(full) == 238
    assert {row["id"] for row in full} == set(tracked) == set(map(int, docs["augments.json"]))
    assert snapshot.bundle == load_bundle({**docs, CHERRY: full}, is_fallback=True)
    assert len(extras) == 240 and MISSING_PING in extras
    assert all(row.keys() == MISSING_PING.keys() for row in extras)
    assert len({normalize_text(row["nameTRA"]) for row in extras} - {""}) == 239
    for row in extras:
        name = row["nameTRA"]
        result = snapshot.matcher.match(name)
        assert result.known_untracked and not result.low_confidence, name
        assert result.name == name and result.augment_id is None


@pytest.mark.parametrize("display", ["？？？", "???"])
def test_only_verified_missing_ping_accepts_punctuation(display):
    real = dict(MISSING_PING, nameTRA=display)
    invalid = [
        {"id": 1424, "nameTRA": display},
        dict(real, id=9876),
        dict(real, augmentNameId="ARAM_Placeholder"),
        dict(real, nameTRA="！！！"),
        dict(real, nameTRA="??"),
    ]
    assert list(_extra_augment_names([*invalid, real], {})) == [display]


def test_rebuilding_preserves_compact_extras_without_expanding_effects(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from scripts.build_fallback import build_fallback

    source = copytree(FALLBACK_DIR, tmp_path / "source")
    output = tmp_path / "output"
    rows = json.loads((source / CHERRY).read_bytes())
    extra = {"id": 9995, "nameTRA": "新强化样例", "augmentNameId": "ARAM_NewAugment"}
    rows.extend([
        {"id": 9991, "nameTRA": "心 灵 净 化！", "augmentNameId": "Duplicate"},
        {"id": 9992, "nameTRA": "尖端发明家", "augmentNameId": "Tracked"},
        {"id": 9993, "nameTRA": "???"},
        {"id": 9994, "nameTRA": "测试占位"},
        {**extra, "summaryDescription": "仅供在线查询", "rarity": "kSilver"},
    ])
    (source / CHERRY).write_text(json.dumps(rows), encoding="utf-8")
    arena = json.loads((source / "static/arena.json").read_bytes())
    arena["augments"].append({"name": extra["nameTRA"], "desc": "不进入离线效果表"})
    (source / "static/arena.json").write_text(json.dumps(arena), encoding="utf-8")
    sample = build_fallback(source, output)
    assert sample["source"] == ARAMHEX_SOURCE and sample["license_url"] == ARAMHEX_LICENSE_URL
    assert ARAMHEX_LICENSE in sample["license"]
    assert (sample["heroes"], sample["augments"], sample["descriptions"]) == (39, 238, 92)
    original_rows = json.loads((FALLBACK_DIR / CHERRY).read_bytes())
    assert json.loads((output / CHERRY).read_bytes()) == [*original_rows, extra]
    for name in ("augments.json", "static/arena.json"):
        assert json.loads((output / name).read_bytes()) == json.loads((FALLBACK_DIR / name).read_bytes())
