"""主窗、浮窗和英雄榜共用的出装方案文案与切换按钮。"""

from PySide6.QtWidgets import QButtonGroup, QHBoxLayout, QSizePolicy, QWidget

from ..models import BuildRoute
from .theme import BORDER, CYAN, GOLD, TEXT, button


def route_items(repo, route: BuildRoute) -> str:
    separator = " → " if route.ordered else " · "
    return separator.join(item.name if (item := repo.get_item(iid)) else f"装备 {iid}" for iid in route.items)


def rate_text(rate: float | None) -> str:
    return f"{rate:.1%}" if rate is not None else "—"


def route_tooltip(repo, route: BuildRoute) -> str:
    return (f"{route.label}  ·  {route_items(repo, route)}\n"
            f"胜率 {rate_text(route.win_rate)}   登场率 {rate_text(route.pick_rate)}   场次 {route.games:,}")


def route_switcher(controller, advice, *, compact=False):
    """窄窗中也给名称和胜率各留一行，避免长装备名挤掉数字。"""
    panel = QWidget()
    row = QHBoxLayout(panel)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(4)
    group = QButtonGroup(panel)
    panel.setStyleSheet(f"""
        QPushButton#buildRoute {{
            background:#0B192D; color:{TEXT}; border:1px solid {BORDER};
            border-radius:10px; padding:0; min-height:{34 if compact else 38}px;
            font-size:{11 if compact else 12}px;
        }}
        QPushButton#buildRoute:hover {{ background:#173551; border-color:{GOLD}; }}
        QPushButton#buildRoute:checked {{ background:#103C4A; color:#8FF7E9; border-color:{CYAN}; }}
    """)
    for route in advice.routes:
        title = ("★ " if route.is_recommended else "") + route.label
        pill = button(f"{title}\n{rate_text(route.win_rate)}")
        pill.setObjectName("buildRoute")
        pill.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        pill.setCheckable(True)
        group.addButton(pill, route.index)
        pill.setChecked(route.index == advice.selected_route_index)
        hint = "再次点击恢复自动推荐" if route.index == controller.selected_build_index else "点击固定本局方案"
        pill.setToolTip(f"{route_tooltip(controller.repo, route)}\n★ 智能推荐  ·  {hint}")
        row.addWidget(pill, 1)
    group.idClicked.connect(lambda index: controller.set_build_route(
        None if controller.selected_build_index == index else index))
    return panel
