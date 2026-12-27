"""绿色版只读启动时，外置离线样本损坏不能遮蔽完整的包内样本。"""

import json
import shutil
import subprocess
import sys

import pytest

from hextech_aram.config import FALLBACK_DIR, PROJECT_ROOT
from hextech_aram.data import repository
from hextech_aram.data.repository import DataRepository


@pytest.fixture
def portable(tmp_path, monkeypatch):
    app = tmp_path / "绿色版"
    external = app / "data/fallback"
    external.mkdir(parents=True)
    packaged = app / "_internal/data/fallback"
    shutil.copytree(FALLBACK_DIR, packaged)
    monkeypatch.setattr(repository, "FROZEN", True)
    monkeypatch.setattr(repository, "FALLBACK_DIR", external)
    monkeypatch.setattr(repository, "PACKAGED_FALLBACK_DIR", packaged)
    return app, external, packaged


@pytest.mark.parametrize("offline", [True, False])
@pytest.mark.parametrize("damage", ["empty", "incomplete", "json", "schema"])
def test_portable_fallback_retries_whole_packaged_snapshot(portable, offline, damage):
    app, external, packaged = portable
    if damage != "empty":
        shutil.copytree(packaged, external, dirs_exist_ok=True)
        meta = json.loads((external / "meta.json").read_bytes())
        meta["matches"] = 42
        (external / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
        damaged = external / "bands/high/heroes.json"
        if damage == "incomplete":
            damaged.unlink()
        else:
            damaged.write_bytes(b"{" if damage == "json" else b"{}")
    before = {p: p.read_bytes() for p in external.rglob("*.json")}
    repo = DataRepository(app / "data/cache", external, offline=offline)
    assert repo.using_fallback and repo.meta.matches == 64_451_257
    assert repo.snapshot.matcher.match("尖端发明家").augment_id == 1002
    assert (repo.cache_error is None) == offline
    assert str(external) in repo.fallback_error and "内置离线样本" in repo.fallback_error
    assert before == {p: p.read_bytes() for p in external.rglob("*.json")}

    if damage != "empty":
        shutil.copyfile(packaged / "bands/high/heroes.json", damaged)
        assert repo.load().meta.matches == 42
        assert repo.fallback_error is None


def test_explicit_unrelated_directory_still_reports_its_own_errors(portable):
    app, _, _ = portable
    with pytest.raises(FileNotFoundError):
        DataRepository(fallback_dir=app / "missing", offline=True)


@pytest.mark.parametrize("with_meipass", [True, False])
def test_frozen_check_command_reports_recovery_and_succeeds(portable, with_meipass):
    app, _, _ = portable
    # 新解释器中按真实导入顺序构建默认路径，不污染当前进程的配置和其他测试。
    bootstrap = """
import runpy, sys
from pathlib import Path
project = Path(sys.argv[1])
sys.path.insert(0, str(project / "src"))
sys.frozen = True
sys.executable = str(Path.cwd() / "HextechAramHelper.exe")
if sys.argv[2] == "True":
    sys._MEIPASS = str(Path.cwd() / "_internal")
sys.argv = ["run.py", "--offline", "--check"]
runpy.run_path(str(project / "run.py"), run_name="__main__")
"""
    result = subprocess.run(
        [sys.executable, "-B", "-X", "utf8", "-c", bootstrap, PROJECT_ROOT, str(with_meipass)],
        cwd=app, text=True, encoding="utf-8", capture_output=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert "离线样本" in result.stdout and "238 个海克斯" in result.stdout
    assert "外部离线样本" in result.stderr and "内置离线样本" in result.stderr
