"""数据层验收。即使本机已有完整缓存，测试也只用离线样本和隔离的临时目录。"""

import json
import runpy
import sys
from dataclasses import replace
from datetime import datetime
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from threading import Event

import pytest
import requests

from hextech_aram import APP_VERSION, config
from hextech_aram.config import (
    ARAMHEX_BASE_URL, BANDS, FALLBACK_DIR, AppSettings, load_settings, save_settings,
)
from hextech_aram.data.loader import load_bundle, prepare_snapshot
from hextech_aram.data.metadata import clean_description, parse_augments
from hextech_aram.data.repository import DataRepository
from hextech_aram.data.snapshot import ARAMHEX_FILES, ALL_FILES, MANIFEST, SnapshotError, decode_files
from hextech_aram.data.sync_service import MIRRORS, SyncError, SyncService


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def fail(*args, **kwargs):
        pytest.fail("测试不应发起网络请求")

    monkeypatch.setattr(requests.Session, "request", fail)


def test_settings_round_trip_and_invalid_values(tmp_path):
    path = tmp_path / "配置" / "settings.json"
    s = load_settings(path)
    assert s == AppSettings()
    assert (s.band, s.ocr_hotkey, s.overlay_hotkey, s.overlay_opacity) == ("all", "F8", "F9", 0.92)
    assert not s.auto_ocr and not s.demo_mode and len(s.ocr_regions) == 3
    assert all(0 <= x < x + w <= 1 and 0 <= y < y + h <= 1 for x, y, w, h in s.ocr_regions)
    s.band, s.demo_mode, s.ocr_hotkey = "high", True, "Ctrl+F8"
    s.ocr_regions[0] = (0.1, 0.2, 0.25, 0.5)
    save_settings(s, path)
    assert s.demo_mode and AppSettings.load(path) == replace(s, demo_mode=False)
    path.write_text(json.dumps({"band": "bad", "overlay_opacity": 2, "ocr_regions": [[]],
                                "auto_ocr": "false", "overlay_hotkey": "F10"}), encoding="utf-8")
    assert load_settings(path) == AppSettings(overlay_hotkey="F10", hide_hotkey="F9")
    path.write_text("{", encoding="utf-8")
    assert load_settings(path) == AppSettings()


@pytest.mark.parametrize("raw, action, legacy", [
    ({}, "ask", True),
    ({"close_to_tray": False}, "ask", False),
    ({"close_to_tray": True}, "ask", True),
    ({"close_action": [], "close_to_tray": False}, "ask", False),
    ({"close_action": "invalid", "close_to_tray": True}, "ask", True),
    ({"close_action": "ask", "close_to_tray": True}, "ask", False),
    ({"close_action": "tray", "close_to_tray": False}, "tray", True),
    ({"close_action": "exit", "close_to_tray": True}, "exit", False),
])
def test_close_action_migration_and_persistence(tmp_path, raw, action, legacy):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    settings = AppSettings.load(path)
    assert settings.close_action == action and settings.close_to_tray is legacy
    settings.save(path)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["close_action"] == action and saved["close_to_tray"] is (action == "tray")
    assert settings == AppSettings.load(path)


def test_portable_paths_follow_exe_and_prefer_local_samples(tmp_path, monkeypatch):
    assert APP_VERSION == config.APP_VERSION
    assert config.APP_DIR == config.BUNDLE_DIR == config.PROJECT_ROOT
    assert config.FALLBACK_DIR == config.PROJECT_ROOT / "data/fallback"
    assert config.ASSETS_DIR == config.PROJECT_ROOT / "assets"
    app, bundle = tmp_path / "绿色 程序", tmp_path / "打包资源"
    (bundle / "data/fallback").mkdir(parents=True)
    (bundle / "assets").mkdir()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(app / "HextechAramHelper.exe"))
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)
    # 在独立命名空间执行，避免改变其他测试已引用的配置类与默认路径。
    paths = runpy.run_path(config.__file__)
    assert (paths["APP_DIR"], paths["BUNDLE_DIR"]) == (app, bundle)
    assert paths["FALLBACK_DIR"] == bundle / "data/fallback"
    assert paths["ASSETS_DIR"] == bundle / "assets"
    for key, relative in {"DATA_DIR": "data", "CACHE_DIR": "data/cache",
                          "ICON_CACHE_DIR": "data/icons", "UPDATES_DIR": "data/updates",
                          "SETTINGS_PATH": "settings.json", "DB_PATH": "data/personal.db",
                          "LOGS_DIR": "logs"}.items():
        assert paths[key] == app / relative
    paths["AppSettings"]().save()
    assert (app / "settings.json").is_file() and not (bundle / "settings.json").exists()
    (app / "data/fallback").mkdir(parents=True)
    (app / "assets").mkdir()
    paths = runpy.run_path(config.__file__)
    assert paths["FALLBACK_DIR"] == app / "data/fallback"
    assert paths["ASSETS_DIR"] == app / "assets"
    monkeypatch.delattr(sys, "_MEIPASS")
    assert runpy.run_path(config.__file__)["BUNDLE_DIR"] == app


@pytest.mark.parametrize("hours", [True, -1, 0, 169, 2.5, "6", None])
def test_bad_sync_settings_do_not_discard_valid_preferences(tmp_path, hours):
    path = tmp_path / "settings.json"
    path.write_bytes(_json({
        "band": "high", "auto_sync_data": 0, "auto_sync_interval_hours": hours,
        "data_mirror": [], "custom_data_base_url": "http://localhost.evil.com",
        "last_data_sync_at": "坏时间", "auto_check_app_update": "false",
        "update_source": "file:///etc/update.json", "ignored_update_version": {"bad": True},
    }))
    assert AppSettings.load(path) == AppSettings(band="high", update_source="")


@pytest.mark.parametrize("url,source", [
    ("http://localhost:8888/data", "owner/repo"),
    ("http://127.0.0.1:9090", "gitee:owner/repo"),
    ("https://example.org/stats", "https://example.org/update-manifest.json"),
])
def test_sync_and_update_settings_roundtrip(tmp_path, url, source):
    path = tmp_path / "settings.json"
    settings = AppSettings(auto_sync_data=False, auto_sync_interval_hours=168,
                           data_mirror="custom", custom_data_base_url=url + "///",
                           last_data_sync_at="2026-10-09T20:00:00Z", auto_check_app_update=False,
                           update_source=source, ignored_update_version="0.3.0-rc.2")
    settings.save(path)
    settings.custom_data_base_url = url
    assert AppSettings.load(path) == settings


def test_offline_fallback_is_self_contained(tmp_path):
    repo = DataRepository(cache_dir=tmp_path / "missing")
    assert repo.using_fallback
    assert (repo.meta.patch, repo.meta.mode, repo.meta.matches) == ("16.24", "normal", 64_451_257)
    assert repo.meta.license == "CC BY-NC 4.0"
    assert len(repo.list_heroes()) >= 30
    augments = repo.get_all_augments()
    assert len(augments) >= 60
    assert sum(bool(aug.description) for aug in augments) >= 60
    assert all(aug.small_icon_url and aug.large_icon_url for aug in augments)
    assert all(not any(mark in aug.description for mark in ("@", "<", "{{")) for aug in augments)
    for hero in repo.list_heroes():
        builds = repo.get_core_builds(hero.hero_id)
        assert builds and all(len(build.items) == 3 for build in builds)
        assert all(repo.get_item(i) for build in builds for i in build.items)
        assert all(repo.get_item(s.item_id) for s in repo.get_hero_items(hero.hero_id))
        for band in BANDS:
            assert repo.get_hero(hero.hero_id, band)
            stats = repo.get_hero_augments(hero.hero_id, band)
            assert stats and all(repo.get_augment(s.augment_id) for s in stats)
            assert repo.get_hero_spells(hero.hero_id, band)
    assert not list(tmp_path.iterdir())


def test_band_switch_and_multi_source_lookup(tmp_path):
    repo = DataRepository(tmp_path)
    ashe = repo.get_hero(22)
    assert repo.find_hero_by_name(" 艾希 ") == repo.find_hero_by_name("aShE") == ashe
    assert repo.find_hero_by_name("寒冰射手") == ashe
    assert ashe.games == 9_462_692 and ashe.win_rate == 0.43987
    assert "Marksman" in ashe.tags and ashe.icon_url.endswith("/champion/Ashe.png")
    assert repo.get_hero(22, "casual").games == 4_672_607
    assert repo.get_hero(22) == ashe  # 单次覆盖不修改默认分段。
    repo.set_band("high")
    assert repo.get_hero(22).games == 598_672
    assert repo.get_hero_augments(22)[0].games == 104_965
    assert repo.get_hero_augments(22, "mid")[0].games == 639_787
    combo = repo.get_hero_spells(22)[0]
    assert combo.combo_key == "4+6" and combo.games == 468_581
    assert combo.spell_ids == (4, 6) and combo.spell_names == ("闪现", "幽灵疾步")
    assert combo.icon_urls[0].endswith("/spell/SummonerFlash.png")
    assert repo.get_hero_spells(22, "all")[0].games == 6_238_335
    aug = repo.get_augment(1002)
    assert aug.name == "尖端发明家" and aug.rarity == "gold" and "kUtility" in aug.tags
    assert "100装备急速" in aug.description and aug.small_icon_url.endswith("apexinventor_small.png")
    ref = repo.get_augment_items(1, 3081)[0]
    assert ref.baseline.games == 1_420_039 and ref.control.wins == 484_267
    assert repo.get_item(ref.item_id).name == ref.name == "风暴狂涌"
    build = repo.get_core_builds(1)[0]
    assert build.items == (3118, 3116, 6653) and build.ordered
    assert build.win_rate == pytest.approx(build.wins / build.games)
    assert repo.get_hero(-1) is None and repo.find_hero_by_name("") is None
    assert repo.get_hero_augments(-1) == [] and repo.get_item(-1) is None
    with pytest.raises(ValueError):
        repo.set_band("top")


def test_html_placeholders_and_id_vs_name_alignment():
    text = "<b>提升@Power*100@%</b><br>持续@TIME@秒。&nbsp;@Unknown@"
    assert clean_description(text, {"power": [0.35, 0.5], "time": [2.5]}) == "提升35% 持续2.5秒。"
    cherry = [{"id": 17, "nameTRA": "同名", "summaryDescription": "<i>摘要</i>",
               "augmentDisplayTags": ["kDamage"], "augmentSmallIconPath": "/Foo/ID17.png"},
              {"id": 18, "nameTRA": "同名", "augmentSmallIconPath": "/Foo/ID18.png"}]
    arena = {"augments": [{"id": 17, "name": "别名", "desc": "错误描述"},
                          {"id": 90, "name": "同名", "tooltip": "加@x@。", "dataValues": {"x": [5]}}]}
    info = parse_augments(cherry, arena)[17]
    assert info.small_icon_url.endswith("/foo/id17.png")
    assert info.summary == "摘要" and info.description == info.tooltip == "加5。"


def _json(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False).encode("utf-8")


class MockServer:
    """以真实离线字段模拟远端，按 URL 响应，独立生成新版清单。"""

    path = "patches/16.24/normal"
    base = f"{ARAMHEX_BASE_URL}/{path}/"
    cd = "https://raw.communitydragon.org/latest"
    arena = f"{cd}/cdragon/arena/zh_cn.json"

    def __init__(self):
        self.calls = []
        self.manifest = {"patch": "16.24", "mode": "normal", "path": self.path, "files": {}}
        static = FALLBACK_DIR / "static"
        version = json.loads((static / "version.json").read_bytes())
        dd = "https://ddragon.leagueoflegends.com"
        self.urls = {
            f"{dd}/api/versions.json": _json([version, "16.23.1"]),
            f"{dd}/cdn/{version}/data/zh_CN/champion.json": (static / "champion.json").read_bytes(),
            f"{dd}/cdn/{version}/data/zh_CN/summoner.json": (static / "summoner.json").read_bytes(),
            f"{self.cd}/plugins/rcp-be-lol-game-data/global/zh_cn/v1/cherry-augments.json":
                (static / "cherry-augments.json").read_bytes(),
            self.arena: (static / "arena.json").read_bytes(),
        }
        for name in ARAMHEX_FILES:
            self.update(name, (FALLBACK_DIR / name).read_bytes())

    def update(self, name, raw):
        self.urls[self.base + name] = raw
        self.manifest["files"][name] = {"sha256": sha256(raw).hexdigest(), "size": len(raw)}

    def get(self, url, *, headers, timeout, stream):
        assert stream
        self.calls.append(url)
        if url.startswith(self.cd):
            assert "Mozilla/" in headers["User-Agent"]
        assert timeout > 0
        raw = _json(self.manifest) if url == f"{ARAMHEX_BASE_URL}/latest.json" else self.urls[url]
        if isinstance(raw, Exception):
            raise raw
        response = requests.Response()
        response.status_code = 200
        response.raw = BytesIO(raw)
        return response


@pytest.fixture
def synced(tmp_path):
    server = MockServer()
    service = SyncService(tmp_path / "cache", session=server)
    events = []
    root = service.sync(lambda *args: events.append(args))
    assert root == service.cache_dir / "aramhex/16.24/normal"
    assert len(events) == 25 and all((s, t) == (i, 25) and msg for i, (s, t, msg) in enumerate(events, 1))
    assert len([url for url in server.calls if url.startswith(server.base)]) == 18
    server.calls.clear()
    return service, server, root


def test_sync_hit_and_repair(synced):
    service, server, root = synced
    repo = DataRepository(service.cache_dir)
    assert not repo.using_fallback and repo.get_hero(22).en_key == "Ashe"
    service.sync()
    assert not [url for url in server.calls if url.startswith(server.base)]
    broken = root / "bands/high/heroes.json"
    broken.write_bytes(b"{}")
    assert repo.load().meta.is_fallback
    service.sync()
    assert [url for url in server.calls if url.startswith(server.base)] == [server.base + "bands/high/heroes.json"]
    assert not repo.load().meta.is_fallback


@pytest.mark.parametrize("failure", ["hash", "timeout", "empty", "schema", "missing_items", "publish"])
def test_sync_failure_preserves_last_good_snapshot(synced, failure, monkeypatch):
    service, server, root = synced
    before = {p: p.read_bytes() for p in service.cache_dir.rglob("*") if p.is_file()}
    for name in ("meta.json", "heroes.json"):
        server.update(name, (root / name).read_bytes() + b" ")
    if failure == "hash":
        server.urls[server.base + "heroes.json"] += b" "
    elif failure == "timeout":
        server.urls[server.arena] = requests.Timeout("模拟超时")
    elif failure == "empty":
        server.urls[server.arena] = b"{}"
    elif failure == "missing_items":
        server.update("item_metadata.json", b"{}")
    elif failure == "schema":
        heroes = json.loads((root / "heroes.json").read_bytes())
        heroes["22"]["rank"] = None
        server.update("heroes.json", _json(heroes))
    elif failure == "publish":
        original = Path.replace

        def replace(source, target):
            if target == root / "heroes.json":
                raise PermissionError("模拟 Windows 文件占用")
            return original(source, target)

        monkeypatch.setattr(Path, "replace", replace)
    with pytest.raises(SyncError, match="SHA-256" if failure == "hash" else "同步失败"):
        service.sync()
    after = {p: p.read_bytes() for p in service.cache_dir.rglob("*") if p.is_file()}
    assert before == after and not DataRepository(service.cache_dir).using_fallback


def test_incomplete_manifest_leaves_first_run_offline(tmp_path):
    server = MirrorServer()
    del server.manifest["files"]["bands/mid/hero_spells.json"]
    with pytest.raises(SyncError, match="hero_spells.json"):
        SyncService(tmp_path, session=server).sync()
    assert server.calls == [f"{base}/latest.json" for base in MIRRORS.values()]
    assert not list(tmp_path.iterdir())
    assert DataRepository(tmp_path).using_fallback


def test_export_import_round_trip_and_reject_bad_package(synced, tmp_path):
    service, server, root = synced
    with pytest.raises(SyncError):
        service.export_bundle(service.cache_dir / MANIFEST)
    path = service.export_bundle(tmp_path / "本地数据包.json")
    other = SyncService(tmp_path / "another")
    imported = other.import_bundle(path)
    assert not server.calls
    assert DataRepository(other.cache_dir).bundle == DataRepository(service.cache_dir).bundle
    assert (imported / "heroes.json").read_bytes() == (root / "heroes.json").read_bytes()
    for name in ("heroes.json", "static/arena.json", "../outside.json", "path"):
        package = json.loads(path.read_bytes())
        if name == "path":
            package["manifest"]["patch"] = "../outside"
        else:
            package["files"][name] = "{}"
        bad = tmp_path / "bad.json"
        bad.write_bytes(_json(package))
        with pytest.raises(SyncError):
            other.import_bundle(bad)
        assert not DataRepository(other.cache_dir).using_fallback
    assert not (tmp_path / "outside.json").exists()


@pytest.mark.parametrize("ocr,overlay,expected", [
    ("Ctrl+Control+X", "Alt+Z", ("F8", "Alt+Z")),
    ("Ctrl+Shift+X", "F25", ("Ctrl+Shift+X", "F9")),
    ("Ctrl+Shift+X", "shift+control+x", ("Ctrl+Shift+X", "F9")),
    ("F9", "F8", ("F9", "F8")),
    ("F9", None, ("F8", "F9")),
])
def test_hotkey_config_uses_registration_syntax(tmp_path, ocr, overlay, expected):
    path = tmp_path / "settings.json"
    path.write_bytes(_json({"ocr_hotkey": ocr, "overlay_hotkey": overlay, "band": "mid"}))
    settings = load_settings(path)
    assert (settings.ocr_hotkey, settings.overlay_hotkey) == expected
    assert settings.band == "mid"


@pytest.mark.parametrize("ocr,overlay,hide,expected", [
    ("F10", "F9", None, "F8"),
    ("F10", "F8", "F8", "F9"),
    ("F9", "F8", "f9", "F10"),
    ("Ctrl+Shift+X", "F9", "SHIFT + control + x", "F10"),
    ("Ctrl+Shift+X", "F9", "Ctrl+Control+X", "F10"),
    ("F10", "F8", "Alt+X", "Alt+X"),
])
def test_hide_hotkey_preserves_existing_shortcuts(tmp_path, ocr, overlay, hide, expected):
    path = tmp_path / "settings.json"
    raw = {"ocr_hotkey": ocr, "overlay_hotkey": overlay, "close_to_tray": "false"}
    if hide is not None:
        raw["hide_hotkey"] = hide
    path.write_bytes(_json(raw))
    settings = AppSettings.load(path)
    assert (settings.ocr_hotkey, settings.overlay_hotkey, settings.hide_hotkey) == (ocr, overlay, expected)
    assert settings.close_to_tray and settings.hide_main_on_game_start
    assert not settings.show_overlay_on_game_start and settings.restore_main_on_game_end


@pytest.mark.parametrize("table,field,value", [
    ("augments", "name", None), ("augments", "name", ["异常"]),
    ("heroes", "name", "  "), ("heroes", "title", None), ("heroes", "win_rate", False),
    ("item_metadata", "name", 123), ("item_metadata", "types", "AP"),
    ("item_metadata", "icon", None), ("item_metadata", "into", [False]),
    ("static/champion", "id", None), ("static/champion", "tags", [None]),
    ("core_builds", "items", ["1001"]), ("core_builds", "win", None),
])
def test_invalid_core_fields_rejected(table, field, value):
    docs = decode_files({name: (FALLBACK_DIR / name).read_bytes() for name in ALL_FILES})
    rows = docs[table + ".json"]
    row = next(iter(rows.get("data", rows).values()))
    if table == "core_builds":
        row = row[0]
    row[field] = value
    with pytest.raises(SnapshotError):
        load_bundle(docs)


def test_ignore_unrelated_static_placeholder_but_validate_active_name():
    docs = decode_files({name: (FALLBACK_DIR / name).read_bytes() for name in ALL_FILES})
    cherry = docs["static/cherry-augments.json"]
    cherry.append({"id": 3176, "nameTRA": "   "})
    assert 3176 not in load_bundle(docs).augments
    cherry[0]["nameTRA"] = None
    with pytest.raises(SnapshotError, match="静态名称"):
        load_bundle(docs)


def test_extra_static_augment_names_only_extend_ocr():
    docs = decode_files({name: (FALLBACK_DIR / name).read_bytes() for name in ALL_FILES})
    cherry = docs["static/cherry-augments.json"]
    # 排除离线词库自带的补充名和正式问号卡，只验证下方注入的记录。
    cherry[:] = [row for row in cherry if str(row["id"]) in docs["augments.json"]]
    extras = ("心灵净化", "卡皮巴拉空投", "雪球扭蛋机", "魄罗爆破手")
    invalid = ("", "  ", "？？？", "TFT_测试用", "Test_Augment", "占位符", "123", None, 42)
    cherry.extend({"id": i, "nameTRA": name} for i, name in enumerate((*extras, *invalid), 10000))
    cherry.append({"id": 11000, "augmentNameId": "TFT_Foo", "nameTRA": "不应出现"})
    snapshot = prepare_snapshot(docs)
    assert len(snapshot.bundle.augments) == 238
    assert set(snapshot.bundle.augments) == set(map(int, docs["augments.json"]))
    for name in extras:
        match = snapshot.matcher.match(name)
        assert match.known_untracked and match.name == name and not match.low_confidence
        assert all(aug.name != name for aug in snapshot.matcher.search(name))
    for name in (*invalid, "不应出现"):
        assert not snapshot.matcher.match(str(name)).known_untracked


def test_null_augment_rejected_before_sync_import_and_cache_publish(synced, tmp_path):
    service, server, root = synced
    package_path = service.export_bundle(tmp_path / "package.json")
    package = json.loads(package_path.read_bytes())
    name = "augments.json"
    good = (root / name).read_bytes()
    augments = json.loads(good)
    augments["1002"]["name"] = None
    bad = _json(augments)
    server.update(name, bad)
    snapshot = service.last_snapshot
    with pytest.raises(SyncError, match="海克斯名称"):
        service.sync()
    package["manifest"]["files"][name] = server.manifest["files"][name]
    package["files"][name] = bad.decode()
    package_path.write_bytes(_json(package))
    with pytest.raises(SyncError, match="海克斯名称"):
        service.import_bundle(package_path)
    assert (root / name).read_bytes() == good and service.last_snapshot is snapshot
    # 模拟旧版本已接受错误数据，原始字节与清单哈希一致。
    (root / name).write_bytes(bad)
    (service.cache_dir / MANIFEST).write_bytes(_json(package["manifest"]))
    repo = DataRepository(service.cache_dir)
    assert repo.using_fallback and "海克斯名称" in repo.cache_error
    assert repo.snapshot.matcher.match("尖端发明家").augment_id == 1002


def test_derived_index_failure_preserves_disk_and_uses_fallback(synced, monkeypatch):
    from hextech_aram.data import loader
    service, server, root = synced
    original = loader.AugmentMatcher

    def reject_index(augments, *, extra_names):
        if any(aug.name == "无法建索引" for aug in augments):
            raise ValueError("无法建索引")
        return original(augments, extra_names=extra_names)

    monkeypatch.setattr(loader, "AugmentMatcher", reject_index)
    path = root / "augments.json"
    good = path.read_bytes()
    bad = good.replace("尖端发明家".encode(), "无法建索引".encode())
    server.update(path.name, bad)
    with pytest.raises(SyncError, match="无法建索引"):
        service.sync()
    assert path.read_bytes() == good
    manifest_path = service.cache_dir / MANIFEST
    manifest = json.loads(manifest_path.read_bytes())
    manifest["files"][path.name] = server.manifest["files"][path.name]
    manifest_path.write_bytes(_json(manifest))
    path.write_bytes(bad)
    repo = DataRepository(service.cache_dir)
    assert repo.using_fallback and repo.cache_error == "无法建索引"


@pytest.mark.parametrize("name", ["data/personal.db", "settings.json", "update-manifest.json", "src/app.py",
                                  "data/fallback/augments.json", "scripts/package_desktop.py"])
def test_package_export_cannot_replace_project_files(synced, tmp_path, name):
    service, *_ = synced
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"keep")
    with pytest.raises(SyncError, match="不能覆盖"):
        service.export_bundle(path)
    assert path.read_bytes() == b"keep"


def test_sync_interrupts_stream_before_publication(tmp_path, monkeypatch):
    stopping = Event()
    service = SyncService(tmp_path, session=MockServer(), stopping=stopping)

    def chunks(response, size):
        yield b"{"
        stopping.set()
        yield b" "
        pytest.fail("应停止读取后续分块")

    monkeypatch.setattr(requests.Response, "iter_content", chunks)
    with pytest.raises(SyncError, match="取消同步"):
        service.sync()
    assert not list(tmp_path.iterdir())


class MirrorServer(MockServer):
    """为每个源单独指定故障，未指定的文件仍由离线夹具生成。"""

    def __init__(self):
        super().__init__()
        self.manifest["seq"] = 29
        self.faults = {}

    def get(self, url, **options):
        relative = next((url[len(base) + 1:] for base in self.bases if url.startswith(base + "/")), None)
        if relative is None:
            return super().get(url, **options)
        self.calls.append(url)
        value = self.faults.get(url)
        if isinstance(value, Exception):
            raise value
        response = requests.Response()
        response.status_code = value if isinstance(value, int) else 200
        if value is None:
            value = (_json(self.manifest) if relative == "latest.json"
                     else self.urls[f"{ARAMHEX_BASE_URL}/{relative}"])
        response.raw = BytesIO(value if isinstance(value, bytes) else b"")
        return response

    custom = "http://localhost:2888/stats"
    bases = (*MIRRORS.values(), custom,
             *(MIRRORS[name].replace("@main", "@data-v29") for name in ("jsdelivr", "fastly")))


def test_mirror_failover_per_file_and_summary(tmp_path):
    server = MirrorServer()
    github, cdn, fastly = MIRRORS.values()
    first = f"{server.path}/meta.json"
    second = f"{server.path}/augments.json"
    pinned = cdn.replace("@main", "@data-v29")
    pinned_fastly = fastly.replace("@main", "@data-v29")
    server.faults.update({
        f"{github}/latest.json": requests.Timeout("超时"),
        f"{github}/{first}": b"tampered",
        f"{pinned}/{first}": 404,
        f"{github}/{second}": 206,
        f"{pinned}/{second}": b"tampered",
    })
    result = SyncService(tmp_path, session=server).sync()
    assert server.calls[:8] == [
        f"{github}/latest.json", f"{cdn}/latest.json",
        f"{github}/{first}", f"{pinned}/{first}", f"{cdn}/{first}",
        f"{github}/{second}", f"{pinned}/{second}", f"{pinned_fastly}/{second}",
    ]
    assert (result.patch, result.seq, result.all_cached) == ("16.24", 29, False)
    assert result.source_used == "jsdelivr,fastly,github"
    assert datetime.fromisoformat(result.synced_at).tzinfo is not None
    assert (result / "meta.json").read_bytes() == (FALLBACK_DIR / "meta.json").read_bytes()
    assert not DataRepository(tmp_path).using_fallback


def test_api_error_with_200_status_retries_another_mirror(tmp_path):
    server = MirrorServer()
    server.faults[f"{ARAMHEX_BASE_URL}/latest.json"] = b'{"message":"busy"}'
    result = SyncService(tmp_path, session=server).sync()
    assert result.source_used == "jsdelivr,github"
    assert not DataRepository(tmp_path).using_fallback


@pytest.mark.parametrize("bad", [
    {"files": None}, {"files": []}, {"files": {}},
    {"patch": None}, {"patch": ""}, {"mode": []}, {"path": False}, {"path": ""},
    {"static_sha256": None}, {"static_sha256": {"static/version.json": "z" * 64}},
])
def test_invalid_manifest_structure_retries_before_downloading_files(tmp_path, bad):
    server = MirrorServer()
    first = f"{MIRRORS['github']}/latest.json"
    server.faults[first] = _json(server.manifest | bad)
    result = SyncService(tmp_path, session=server).sync()
    assert server.calls[:2] == [first, f"{MIRRORS['jsdelivr']}/latest.json"]
    assert result.source_used == "jsdelivr,github"
    assert not DataRepository(tmp_path).using_fallback


@pytest.mark.parametrize("entry", [
    pytest.param(None, id="missing"), [], {}, {"sha256": 1},
    {"sha256": "a" * 63}, {"sha256": "G" * 64},
])
def test_invalid_required_digest_retries_even_for_last_band_file(tmp_path, entry):
    server = MirrorServer()
    first = f"{MIRRORS['github']}/latest.json"
    name = ARAMHEX_FILES[-1]
    files = server.manifest["files"].copy()
    if entry is None:
        del files[name]
    else:
        files[name] = entry
    server.faults[first] = _json(server.manifest | {"files": files})
    server.manifest["files"][name]["sha256"] = server.manifest["files"][name]["sha256"].upper()
    result = SyncService(tmp_path, session=server).sync()
    assert server.calls[:2] == [first, f"{MIRRORS['jsdelivr']}/latest.json"]
    assert result.source_used == "jsdelivr,github"
    assert not DataRepository(tmp_path).using_fallback


def test_no_valid_manifest_leaves_cache_untouched(synced):
    service, _, _ = synced
    server = MirrorServer()
    service.session = server
    server.faults = dict(zip((f"{base}/latest.json" for base in MIRRORS.values()),
                             (b"<html>error</html>", 403, 302)))
    before = (service.cache_dir / MANIFEST).read_bytes()
    with pytest.raises(SyncError, match="github.*jsdelivr.*fastly"):
        service.sync()
    assert server.calls == list(server.faults)
    assert (service.cache_dir / MANIFEST).read_bytes() == before
    assert not DataRepository(service.cache_dir).using_fallback


@pytest.mark.parametrize("field,bad", [("path", "../other"), ("patch", "C:/outside")])
def test_remote_manifest_cannot_traverse_directories(tmp_path, field, bad):
    server = MirrorServer()
    server.manifest[field] = bad
    with pytest.raises(SyncError, match="版本"):
        SyncService(tmp_path, session=server).sync()
    assert server.calls == [f"{ARAMHEX_BASE_URL}/latest.json"]
    assert not list(tmp_path.iterdir())


def test_unsafe_path_stops_even_if_manifest_also_lacks_required_files(tmp_path):
    server = MirrorServer()
    first = f"{MIRRORS['github']}/latest.json"
    server.faults[first] = _json({"path": "../../outside", "files": {}})
    with pytest.raises(SyncError, match="版本"):
        SyncService(tmp_path, session=server).sync()
    assert server.calls == [first]
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("mirror", ["jsdelivr", "fastly"])
def test_cdn_prefers_pinned_tag_then_main_on_404(tmp_path, mirror):
    server = MirrorServer()
    base = MIRRORS[mirror]
    file = f"{server.path}/meta.json"
    pinned = base.replace("@main", "@data-v29")
    server.faults[f"{pinned}/{file}"] = 404
    result = SyncService(tmp_path, session=server, mirror=mirror).sync()
    assert result.source_used == mirror
    assert server.calls[:3] == [f"{base}/latest.json", f"{pinned}/{file}", f"{base}/{file}"]
    assert server.calls[3].startswith(pinned)


def test_custom_mirror_normalization_and_recovery(tmp_path):
    server = MirrorServer()
    server.faults[f"{server.custom}/latest.json"] = 503
    server.manifest["seq"] = True  # 布尔值不能当作整数标签。
    result = SyncService(tmp_path, session=server).sync(
        mirror="custom", custom_data_base_url=server.custom + "///",
    )
    assert server.calls[:3] == [f"{server.custom}/latest.json", f"{ARAMHEX_BASE_URL}/latest.json",
                                f"{server.custom}/{server.path}/meta.json"]
    assert result.source_used == "github,custom" and result.seq is None


@pytest.mark.parametrize("bad", ["file:///C:/abc", "http://example.com", "https://host/?unsafe=1"])
def test_sync_rejects_unsafe_custom_base(tmp_path, bad):
    server = MirrorServer()
    with pytest.raises(SyncError, match="自定义数据源"):
        SyncService(tmp_path, session=server, mirror="custom", custom_data_base_url=bad).sync()
    assert not server.calls and not list(tmp_path.iterdir())


def test_all_mirrors_corrupt_keep_committed_cache(tmp_path):
    server = MirrorServer()
    service = SyncService(tmp_path, session=server)
    result = service.sync()
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    server.update("meta.json", (result / "meta.json").read_bytes() + b" ")
    for base in MIRRORS.values():
        url = base.replace("@main", "@data-v29") + f"/{server.path}/meta.json"
        server.faults[url] = b"tampered"
    with pytest.raises(SyncError, match="SHA-256.*jsdelivr.*fastly"):
        service.sync()
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}


def test_cached_sync_checks_static_hashes_and_downloads_only_manifest(synced):
    service, server, root = synced
    assert service.sync().all_cached
    assert server.calls == [f"{ARAMHEX_BASE_URL}/latest.json"]
    arena = root / "static/arena.json"
    arena.write_bytes(b"bad")
    assert not service.sync().all_cached
    assert arena.read_bytes() == server.urls[server.arena]


def test_optional_static_digests_are_mandatory_when_provided(synced):
    service, server, _ = synced
    previous = (service.cache_dir / MANIFEST).read_bytes()
    server.manifest["static_sha256"] = json.loads(previous)["static_sha256"]
    server.manifest["static_sha256"]["static/arena.json"] = "0" * 64
    with pytest.raises(SyncError, match="arena.json 的 SHA-256"):
        service.sync()
    assert (service.cache_dir / MANIFEST).read_bytes() == previous
