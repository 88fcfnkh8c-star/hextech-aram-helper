"""构建、下载和原地安装测试共用的绿色版目录布局。"""

from pathlib import Path

import pytest

from hextech_aram.data.snapshot import ALL_FILES


@pytest.fixture
def release(monkeypatch):
    """仅导入发布工具供隔离测试调用，不以脚本方式启动构建。"""
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from scripts import build_release

    return build_release


@pytest.fixture
def portable_files():
    """模拟发行资源，主程序由各用例单独指定。"""
    modules = ("Core", "Gui", "Widgets", "Network")
    return {
        "_internal/python315.dll": b"python",
        "_internal/base_library.zip": b"library",
        "_internal/PySide6/plugins/platforms/qwindows.dll": b"platform",
        **{f"_internal/PySide6/Qt6{x}.dll": b"qt" for x in modules},
        **{f"_internal/PySide6/Qt{x}.pyd": b"module" for x in modules},
        "_internal/assets/hextech_icon.ico": b"icon",
        "_internal/assets/hextech_emblem.png": b"emblem",
        **{f"_internal/data/fallback/{name}": b"{}" for name in ALL_FILES},
    }
