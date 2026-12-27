"""生成不含个人配置、战绩和缓存的桌面源码包。"""

import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from hextech_aram.config import APP_VERSION
from hextech_aram.data.snapshot import ALL_FILES


def build_archive(target: Path):
    root = Path(__file__).resolve().parents[1]
    target.parent.mkdir(parents=True, exist_ok=True)
    files = [root / name for name in ("README.md", "requirements.txt", "pyproject.toml",
                                       "run.py", "start.bat")]
    # 构建绿色版后附上同版本的公开清单，避免把上版下载链接带入新源码包。
    manifest = root / "update-manifest.json"
    if manifest.is_file() and json.loads(manifest.read_text(encoding="utf-8")).get("version") == APP_VERSION:
        files.append(manifest)
    guide = root / "dist" / "HextechAramHelper" / "使用说明.txt"
    if guide.is_file() and guide.read_text(encoding="utf-8").startswith(f"海克斯大乱斗助手 v{APP_VERSION} "):
        files.append(guide)
    for name in ("hextech_icon.ico", "hextech_emblem.png", "hextech_emblem_raw.jpg"):
        asset = root / "assets" / name
        if asset.is_file():
            files.append(asset)
    for folder, pattern in (("src/hextech_aram", "*.py"), ("scripts", "*.py"),
                            ("tests", "test_*.py"), ("tests", "conftest.py")):
        files.extend(sorted((root / folder).rglob(pattern)))
    files.extend(root / "data" / "fallback" / name for name in ALL_FILES)
    if any(p.is_symlink() or p.is_junction() for p in (target, *target.parents)):
        raise ValueError("源码包目标不能位于链接中")
    with TemporaryDirectory(prefix=".source-", dir=target.parent) as folder:
        staged = Path(folder) / target.name
        with ZipFile(staged, "w", compression=ZIP_DEFLATED) as archive:
            for path in files:
                if any(p.is_symlink() or p.is_junction() for p in (path, *path.parents)):
                    raise ValueError(f"源码包含链接，已停止打包。{path}")
                archive.write(path, guide.name if path == guide else path.relative_to(root).as_posix())
        with ZipFile(staged) as archive:
            if bad := archive.testzip():
                raise ValueError(f"源码包校验失败。{bad}")
        staged.replace(target)


if __name__ == "__main__":
    output = Path(__file__).resolve().parents[1] / "dist" / "hextech-aram-helper.zip"
    build_archive(output)
    print("已生成", output)
