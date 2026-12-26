"""生成不含个人配置、战绩和缓存的桌面源码包。"""

import sys
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from hextech_aram.data.snapshot import ALL_FILES


def build_archive(target: Path):
    root = Path(__file__).resolve().parents[1]
    target.parent.mkdir(parents=True, exist_ok=True)
    files = [root / name for name in ("README.md", "requirements.txt", "pyproject.toml",
                                       "run.py", "start.bat")]
    for name in ("hextech_icon.ico", "hextech_emblem.png", "hextech_emblem_raw.jpg"):
        asset = root / "assets" / name
        if asset.is_file():
            files.append(asset)
    for folder, pattern in (("src/hextech_aram", "*.py"), ("scripts", "*.py"),
                            ("tests", "test_*.py")):
        files.extend(sorted((root / folder).rglob(pattern)))
    files.extend(root / "data" / "fallback" / name for name in ALL_FILES)
    with ZipFile(target, "w", compression=ZIP_DEFLATED) as archive:
        for path in files:
            archive.write(path, path.relative_to(root).as_posix())


if __name__ == "__main__":
    output = Path(__file__).resolve().parents[1] / "dist" / "hextech-aram-helper.zip"
    build_archive(output)
    print("已生成", output)
