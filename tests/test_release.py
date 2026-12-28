"""验证构建流程和清单，存在本版本分发包时一并检查实际绿色版。"""

import hashlib
import json
import os
import runpy
import subprocess
import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from PIL import Image

from hextech_aram.config import APP_VERSION, DEFAULT_UPDATE_REPO_URL, DEFAULT_UPDATE_SOURCE
from hextech_aram.data.snapshot import ALL_FILES

ROOT = Path(__file__).resolve().parents[1]


def write_bundle(folder, portable_files, release):
    for name, content in portable_files.items():
        target = folder / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    for asset in (release.ICON, release.EMBLEM):
        (folder / "_internal/assets" / asset.name).write_bytes(asset.read_bytes())
    (folder / release.EXE).write_bytes(b"EXE")


def test_release_uses_versioned_portable_layout_and_sample_allowlist(tmp_path, monkeypatch, release,
                                                                   portable_files):
    assert tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"] == APP_VERSION
    assert release.ARCHIVE == f"HextechAramHelper-v{APP_VERSION}-win64.zip"
    assert all(term in release.DEFAULT_NOTES for term in
               (f"v{APP_VERSION}", "普通海克斯池", "榜单", "城邦四卡", "五杀乐队",
                "三卡", "快步", "全分段参考", "全英雄参考", "不参与评分",
                "F8", "校准", "断线", "神秘卡", "浮窗", "720p", "更新脚本", "关闭主窗口",
                "记住选择", "托盘", "直接退出", "三套出装方案", "F1", "卡内空白处"))
    icon = tmp_path / "icon.ico"
    release.draw_icon(icon)
    with Image.open(icon) as image:
        assert {(16, 16), (32, 32), (48, 48), (256, 256)} <= image.ico.sizes()

    def fake_build(cmd, **kwargs):
        assert "--onedir" in cmd and "--windowed" in cmd and "pytest" in cmd and kwargs["check"]
        hidden = {cmd[i + 1] for i, arg in enumerate(cmd) if arg == "--hidden-import"}
        assert {"mss", "mss.windows.gdi", "cv2", "hextech_aram.ui.single_instance"} <= hidden
        excluded = {cmd[i + 1] for i, arg in enumerate(cmd) if arg == "--exclude-module"}
        assert {"pytest", "torch", "matplotlib", "PySide6.QtWebEngineCore"} <= excluded
        data = {cmd[i + 1] for i, arg in enumerate(cmd) if arg == "--add-data"}
        assert data == {
            f"{ROOT / 'data/fallback' / name}:data/fallback"
            + (f"/{Path(name).parent.as_posix()}" if "/" in name else "")
            for name in ALL_FILES
        } | {f"{release.ICON}:assets", f"{release.EMBLEM}:assets"}
        version = Path(cmd[cmd.index("--version-file") + 1]).read_text(encoding="utf-8")
        assert f"StringStruct('ProductVersion', '{APP_VERSION}')" in version
        folder = Path(cmd[cmd.index("--distpath") + 1]) / release.NAME
        write_bundle(folder, portable_files, release)
        (folder / "_internal/cv2").mkdir()
        (folder / "_internal/cv2/opencv_videoio_ffmpeg510_64.dll").write_bytes(b"video")

    monkeypatch.setattr(subprocess, "run", fake_build)
    app = release.freeze(tmp_path)
    guide = (app / "使用说明.txt").read_text(encoding="utf-8")
    assert all(term in guide for term in (APP_VERSION, "竖版伴侣窗", "三卡直贴 HUD", "按住 F1", "角落热区",
                                          "城邦四卡", "快步（E）", "全分段", "全英雄", "不参与评分",
                                          "Top 4", "F8", "F9", "F10", "托盘", "进游戏",
                                          DEFAULT_UPDATE_SOURCE, "本地包更新", "30 分钟", "透明双翼",
                                          "四级游戏发现", "连接诊断", "单实例唤醒", "白雪", "15 秒", "回滚",
                                          "记住我的选择", "每次询问", "卡内空白处", "恢复自动推荐", "礼盒",
                                          "只读", "AramHex", "CC BY-NC 4.0"))
    release.package(app, "", "测试说明")
    dist = tmp_path / "dist"
    # 以前运行过打包后的程序，重复构建时不能删除或分享本地的用户资料。
    db = dist / release.NAME / "data/personal.db"
    db.parent.mkdir(parents=True)
    db.write_bytes(b"private")
    release.publish(app.parent, dist)
    release.verify_distribution(dist)
    assert db.read_bytes() == b"private"
    assert (dist / release.NAME / release.EXE).read_bytes() == b"EXE"
    archive = dist / release.ARCHIVE
    with ZipFile(archive) as bundle:
        assert set(bundle.namelist()) == {
            f"{release.NAME}/{name}" for name in (release.EXE, "使用说明.txt", *portable_files)
        }
        assert bundle.testzip() is None
    root_manifest = tmp_path / "update-manifest.json"
    assert root_manifest.read_bytes() == (dist / root_manifest.name).read_bytes()
    manifest = json.loads(root_manifest.read_text(encoding="utf-8"))
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    assert manifest["sha256"] == digest
    assert archive.with_suffix(".zip.sha256").read_text(encoding="utf-8").strip() == f"{digest}  {archive.name}"
    assert manifest["size_bytes"] == archive.stat().st_size
    assert manifest["version"] == APP_VERSION and manifest["notes"] == "测试说明"
    assert manifest["download_url"] == f"{DEFAULT_UPDATE_REPO_URL}/releases/download/v{APP_VERSION}/{archive.name}"
    assert manifest["html_url"] == f"{DEFAULT_UPDATE_REPO_URL}/releases/tag/v{APP_VERSION}"
    assert "_说明" not in manifest
    with pytest.raises(ValueError, match="个人数据"):
        release.package(dist / release.NAME, "", "")
    archive.with_suffix(".zip.sha256").write_text("不匹配", encoding="utf-8")
    with pytest.raises(ValueError, match="校验文件"):
        release.verify_distribution(dist)
    root_manifest.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="根目录"):
        release.verify_distribution(dist)


def test_release_cli_uses_custom_repo_and_notes(tmp_path, release, monkeypatch, portable_files):
    def fake_freeze(work):
        app = work / "out" / release.NAME
        write_bundle(app, portable_files, release)
        (app / "使用说明.txt").write_text(release.GUIDE, encoding="utf-8")
        return app

    (tmp_path / "pyproject.toml").write_bytes((ROOT / "pyproject.toml").read_bytes())
    monkeypatch.setattr(sys, "argv", ["build_release.py", "--repo", "friend/app", "--notes", "优化提醒"])
    env = release.main.__globals__
    monkeypatch.setitem(env, "ROOT", tmp_path)
    monkeypatch.setitem(env, "prepare_brand_assets", lambda: None)
    monkeypatch.setitem(env, "freeze", fake_freeze)
    monkeypatch.setitem(env, "verify_exe", lambda app: None)
    monkeypatch.setattr(env["sysconfig"], "get_platform", lambda: "win-amd64")
    release.main()
    manifest = json.loads((tmp_path / "update-manifest.json").read_text(encoding="utf-8"))
    assert manifest["notes"] == "优化提醒"
    assert manifest["html_url"] == f"https://github.com/friend/app/releases/tag/v{APP_VERSION}"
    assert manifest["download_url"] == (
        f"https://github.com/friend/app/releases/download/v{APP_VERSION}/{release.ARCHIVE}"
    )


def test_release_cli_rejects_invalid_repo(release, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["build_release.py", "--repo", "friend/../app"])
    with pytest.raises(SystemExit) as exc:
        release.main()
    assert exc.value.code == 2 and "owner/repo" in capsys.readouterr().err


@pytest.mark.parametrize("previous", ["0.3.0", "0.3.1", "1.0.0"])
def test_remove_only_verified_previous_archive(tmp_path, release, previous):
    archive = tmp_path / f"HextechAramHelper-v{previous}-win64.zip"
    sha = archive.with_suffix(".zip.sha256")
    source = tmp_path / "hextech-aram-helper.zip"
    source.write_bytes(b"source")
    archive.write_bytes(b"old")
    sha.write_text("不匹配", encoding="utf-8")
    release.remove_previous_archive(tmp_path)
    assert archive.exists() and sha.exists()
    sha.write_text(f"{hashlib.sha256(b'old').hexdigest()}  {archive.name}\n", encoding="utf-8")
    release.remove_previous_archive(tmp_path)
    assert not archive.exists() and not sha.exists() and source.read_bytes() == b"source"


def test_remove_all_previous_releases_keeps_unverified_and_unrelated_files(tmp_path, release):
    def bundle(name):
        archive = tmp_path / name
        archive.write_bytes(name.encode())
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        sidecar = archive.with_suffix(".zip.sha256")
        sidecar.write_text(f"{digest}  {name}\n", encoding="utf-8")
        return archive, sidecar

    previous = [path for version in ("0.10.12", "1.1.0", "1.1.1", "1.1.2", "1.1.3")
                for path in bundle(f"{release.NAME}-v{version}-win64.zip")]
    for name in (release.ARCHIVE, "hextech-aram-helper.zip", "HextechAramHelper-vbackup-win64.zip",
                 "HextechAramHelper-v1.0.2-win32.zip", "Other-v1.0.2-win64.zip"):
        bundle(name)
    archive, _ = bundle(f"{release.NAME}-v1.0.2-win64.zip")
    archive.write_bytes(b"changed")
    archive, sidecar = bundle(f"{release.NAME}-v1.0.3-win64.zip")
    sidecar.write_text(f"{hashlib.sha256(archive.read_bytes()).hexdigest()}  wrong.zip\n", "utf-8")
    (tmp_path / f"{release.NAME}-v1.0.4-win64.zip").write_bytes(b"no sidecar")
    keep = {path: path.read_bytes() for path in tmp_path.iterdir() if path not in previous}
    release.remove_previous_archive(tmp_path)
    assert {path: path.read_bytes() for path in tmp_path.iterdir()} == keep


@pytest.mark.parametrize("link,method", [("dist", "is_junction"), ("archive", "is_symlink"),
                                         ("checksum", "is_symlink")])
def test_archive_cleanup_skips_links_without_opening_them(tmp_path, release, monkeypatch, link, method):
    archive = tmp_path / "HextechAramHelper-v1.1.3-win64.zip"
    archive.write_bytes(b"old")
    checksum = archive.with_suffix(".zip.sha256")
    checksum.write_text(f"{hashlib.sha256(b'old').hexdigest()}  {archive.name}\n", "utf-8")
    linked = {"dist": tmp_path, "archive": archive, "checksum": checksum}[link]
    original = getattr(Path, method)
    monkeypatch.setattr(Path, method, lambda path: path == linked or original(path))
    monkeypatch.setattr(hashlib, "file_digest", lambda *_: pytest.fail("读取了链接目标"))
    release.remove_previous_archive(tmp_path)
    assert archive.exists() and checksum.exists()


def test_check_commands_and_published_manifest(release, tmp_path):
    dist = ROOT / "dist"
    archive = dist / release.ARCHIVE
    if archive.exists() or archive.with_suffix(".zip.sha256").exists():
        release.verify_distribution(dist)
        manifest = json.loads((ROOT / "update-manifest.json").read_text(encoding="utf-8"))
        assert manifest["version"] == APP_VERSION
        with archive.open("rb") as stream:
            assert manifest["sha256"] == hashlib.file_digest(stream, "sha256").hexdigest()
        release.verify_exe(dist / release.NAME)
    else:
        release._verify_gui([sys.executable, ROOT / "run.py"], tmp_path)
        # 源码检出不含 dist，仍实际运行两条命令，打包流程及清单由上面的测试独立验证。
        for flags in (["--offline", "--check"], ["--check"]):
            result = subprocess.run([sys.executable, ROOT / "run.py", *flags], cwd=tmp_path,
                                    capture_output=True, encoding="utf-8", timeout=30, check=True,
                                    env={**os.environ, "PYTHONIOENCODING": "utf-8"})
            assert all(name in result.stdout for name in ("英雄", "海克斯", "装备"))


def test_health_marker_exclusive_and_cli_check_cannot_claim_healthy(tmp_path):
    marker = tmp_path / "health.ok"
    args = [sys.executable, ROOT / "run.py", "--offline", "--health-check-file", marker]
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "PYTHONIOENCODING": "utf-8"}
    subprocess.run([*args, "--check"], cwd=tmp_path, env=env, check=True, timeout=20)
    assert not marker.exists()
    marker.write_bytes(b"prior")
    result = subprocess.run([*args, "--gui-self-test"], cwd=tmp_path, env=env, timeout=20)
    assert result.returncode == 1 and marker.read_bytes() == b"prior"


@pytest.mark.parametrize("with_image", [True, False])
def test_prepare_brand_assets(tmp_path, release, with_image):
    if with_image:
        # 非方形原图两侧为红色，中心为青色，等比缩放后保留两侧完整内容。
        raw = Image.new("RGB", (1024, 512), "red")
        raw.paste((0, 200, 190), (256, 0, 768, 512))
        raw.save(tmp_path / "hextech_emblem_raw.jpg")
    release.prepare_brand_assets(tmp_path)
    with Image.open(tmp_path / "hextech_emblem.png") as image:
        assert image.size == (256, 256) and image.mode == "RGBA"
        assert image.getpixel((0, 0))[3] == 0 and image.getpixel((128, 128))[3] == 255
        assert any(0 < x < 255 for x in image.getchannel("A").get_flattened_data())
        if with_image:
            assert image.getpixel((128, 128))[1] >= 190
            assert image.getpixel((16, 128))[0] >= 245
            assert image.getpixel((128, 48))[3] == 0
    with Image.open(tmp_path / "hextech_icon.ico") as image:
        assert image.ico.sizes() == {(s, s) for s in (16, 20, 24, 32, 40, 48, 64, 128, 256)}


def test_windowed_check_prints_utf8_to_pipe(tmp_path):
    python = Path(sys.executable)
    if os.name == "nt":
        python = python.with_name("pythonw.exe")
    result = subprocess.run([python, ROOT / "run.py", "--offline", "--check"], cwd=tmp_path,
                            capture_output=True, encoding="utf-8", timeout=30, check=True)
    assert all(name in result.stdout for name in ("离线样本", "英雄", "海克斯", "装备", "mss ", "cv2 ", "标题预处理通过"))
    assert not result.stderr


def test_sync_command_uses_settings_and_records_time(monkeypatch):
    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.setattr(sys, "argv", ["run.py", "--sync-only"])
    main = runpy.run_path(str(ROOT / "run.py"))["main"]
    settings = SimpleNamespace(data_mirror="custom", custom_data_base_url="https://example.com",
                               band="all", last_data_sync_at="")
    saved = []
    settings.save = lambda: saved.append(settings.last_data_sync_at)
    stamp = "2026-12-12T08:00:00+00:00"

    def service(**kwargs):
        assert kwargs == {"mirror": "custom", "custom_data_base_url": "https://example.com"}
        return SimpleNamespace(sync=lambda cb: SimpleNamespace(synced_at=stamp))

    repo = SimpleNamespace(using_fallback=False, meta=SimpleNamespace(patch="16.24"),
                           list_heroes=list, get_all_augments=list, bundle=SimpleNamespace(items=[]))
    monkeypatch.setitem(main.__globals__, "load_settings", lambda: settings)
    monkeypatch.setitem(main.__globals__, "SyncService", service)
    monkeypatch.setitem(main.__globals__, "DataRepository", lambda **_: repo)
    assert main() == 0
    assert saved == [stamp]
