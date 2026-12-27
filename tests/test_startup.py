"""在独立目录验证桌面启动路径，不导入真实界面或读写用户数据。"""

import json
import os
import runpy
import shutil
import subprocess
import sys
import time
import venv
from pathlib import Path
from zipfile import ZipFile

from hextech_aram.config import APP_VERSION
from hextech_aram.data.snapshot import ALL_FILES


def test_desktop_startup_error_log(tmp_path):
    project = Path(__file__).resolve().parents[1]
    root = tmp_path / "助手 副本"
    launcher = root / "scripts" / "start_desktop.py"
    launcher.parent.mkdir(parents=True)
    shutil.copyfile(project / "scripts" / launcher.name, launcher)
    entry = root / "run.py"
    log = root / "logs" / "startup_error.log"
    entry.write_text("raise SystemExit(0)\n", encoding="utf-8")
    subprocess.run([sys.executable, launcher], cwd=tmp_path, timeout=10, check=True)
    assert not log.exists()

    entry.write_text('raise RuntimeError("初始化异常")\n', encoding="utf-8")
    if os.name == "nt":
        # 验证真实的异步 pythonw 分支，禁用控制台窗口，也无需安装第三方包。
        shutil.copyfile(project / "start.bat", root / "start.bat")
        venv.EnvBuilder(with_pip=False).create(root / ".venv")
        command = ["cmd.exe", "/d", "/c", "start.bat"]
        flags = subprocess.CREATE_NO_WINDOW
    else:
        command, flags = [sys.executable, launcher], 0
    result = subprocess.run(command, cwd=root, creationflags=flags, stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=10)
    assert result.returncode == (0 if os.name == "nt" else 1)
    deadline = time.monotonic() + 5
    while not log.exists() or "RuntimeError: 初始化异常" not in log.read_text(encoding="utf-8"):
        assert time.monotonic() < deadline, "启动失败后没有写入预期的中文错误日志"
        time.sleep(.03)
    assert "run.py" in log.read_text(encoding="utf-8")


def test_package_only_includes_whitelisted_fallback_files(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "path", sys.path.copy())
    root = Path(__file__).resolve().parents[1]
    for name in ("README.md", "requirements.txt", "pyproject.toml", "run.py", "start.bat"):
        (tmp_path / name).touch()
    for name in (*ALL_FILES, "personal.json", "static/private.json"):
        path = tmp_path / "data/fallback" / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.touch()
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "conftest.py").write_bytes(b"# portable_files")
    guide = tmp_path / "dist" / "HextechAramHelper" / "使用说明.txt"
    guide.parent.mkdir(parents=True)
    guide.write_text(f"海克斯大乱斗助手 v{APP_VERSION}  ·  使用说明", encoding="utf-8")
    launcher = scripts / "package_desktop.py"
    shutil.copyfile(root / "scripts/package_desktop.py", launcher)
    target = tmp_path / "archive.zip"
    build_archive = runpy.run_path(str(launcher))["build_archive"]
    manifest = tmp_path / "update-manifest.json"
    manifest.write_text('{"version":"0.3.1"}', encoding="utf-8")
    build_archive(target)
    with ZipFile(target) as archive:
        assert manifest.name not in archive.namelist()
        assert {name for name in archive.namelist() if name.startswith("data/")} == {
            "data/fallback/" + name for name in ALL_FILES
        }
    manifest.write_text(json.dumps({"version": APP_VERSION}), encoding="utf-8")
    build_archive(target)
    with ZipFile(target) as archive:
        assert archive.read(manifest.name) == manifest.read_bytes()
        assert archive.read(guide.name) == guide.read_bytes()
        assert archive.read("tests/conftest.py") == b"# portable_files"
