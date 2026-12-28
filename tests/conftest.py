"""引擎、界面及绿色版发布测试共用的样本。"""

from pathlib import Path

import pytest

from hextech_aram.data.snapshot import ALL_FILES
from hextech_aram.models import HeroAugmentStat


@pytest.fixture
def event_gold_rows():
    """让四张事件卡的场次和胜率都高于普通金卡，确保未过滤时必然占据榜首。"""
    def rows(hero_id):
        events = [HeroAugmentStat(9000, 9000, 1., False, hero_id, aid) for aid in range(3170, 3174)]
        normal = [HeroAugmentStat(1000, wins, wins / 1000, False, hero_id, aid)
                  for aid, wins in ((1002, 540), (1005, 520), (1013, 500), (1020, 480))]
        return events + normal

    return rows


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
