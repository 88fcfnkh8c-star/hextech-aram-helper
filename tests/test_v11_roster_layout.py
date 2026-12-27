"""局内战况使用真实伴侣窗的滚动视口和离屏 Qt 布局。"""

import os
from dataclasses import replace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication, QLabel

from hextech_aram.models import LiveMatchState, LivePlayerState
from hextech_aram.monitor import MatchSnapshot
from hextech_aram.ui.app_controller import AppController
from hextech_aram.ui.main_window import MainWindow
from hextech_aram.ui.theme import apply_theme


def _bounds(widget, parent):
    return QRect(widget.mapTo(parent, QPoint()), widget.size())


def test_expanded_roster_fits_ten_players_in_companion_viewport(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    apply_theme(app)
    c = AppController(offline=True, demo=True, settings_path=tmp_path / "settings.json",
                      db_path=tmp_path / "history.db", icon_dir=tmp_path / "icons", seed=123)
    icon_path = str(tmp_path / "icon.png")
    image = QPixmap(32, 32)
    image.fill(Qt.cyan)
    assert image.save(icon_path)
    monkeypatch.setattr(c, "request_icon", lambda kind, ident: icon_path)
    w = MainWindow(c, register_hotkeys=False)
    try:
        w.resize(QSize(384, 630).grownBy(w.contentsMargins()))
        w.show()
        # 长英雄名、三位数战绩和多出的饰品栏都不能挤掉右侧复活计时。
        items = (3006, 3009, 3020, 3031, 3072, 3089, 3340)
        players = tuple(
            LivePlayerState(hid, level=18, item_ids=items, kills=i, deaths=11, assists=100 + i,
                            is_dead=bool(i % 2), respawn_timer=11.2)
            for i, hid in enumerate((888, 136, 20, 157, 67, 1, 51, 22, 99, 12))
        )
        state = LiveMatchState(players[0], allies=players[1:5], enemies=players[5:])
        c._apply_snapshot(MatchSnapshot("InProgress", live_match=state))
        app.processEvents()
        view = w.match_view.live_view
        view.team_button.click()
        for _ in range(3):
            app.processEvents()

        scroll = w.match_view.currentWidget()
        viewport = scroll.viewport()
        assert w.centralWidget().width() == 384
        assert scroll.horizontalScrollBar().maximum() == 0
        assert not viewport.grab().isNull()
        assert [title.text() for title in view.team_titles] == ["我方 5 人", "敌方 5 人"]
        assert [board.count() for board in view.boards] == [5, 5]
        rows = [board.itemAt(i).widget() for board in view.boards for i in range(5)]
        columns = set()
        bottom = -1
        for i, row in enumerate(rows):
            rect = _bounds(row, viewport)
            assert row.isVisible() and viewport.rect().contains(rect)
            assert rect.top() > bottom
            bottom = rect.bottom()
            assert row.portrait.size() == QSize(26, 26)
            assert row.name.text() and "18 级" in row.level.text()
            assert [value.text() for value in row.kda] == [str(i), "11", str(100 + i)]
            columns.add(tuple(_bounds(value, viewport).x() for value in row.kda))
            assert row.status.text() == ("12s" if i % 2 else "●")
            assert row.inventory.count() == 6
            for index in range(6):
                icon = row.inventory.itemAt(index).widget()
                assert icon.ident == items[index] and 18 <= icon.width() == icon.height() <= 20
                assert icon.pixmap().deviceIndependentSize().toSize() == icon.contentsRect().size()
            occupied = []
            for field in row.findChildren(QLabel):
                bounds = _bounds(field, row)
                assert field.isVisible() and bounds.isValid() and row.rect().contains(bounds)
                assert field.parentWidget().rect().contains(field.geometry())
                assert field.fontMetrics().horizontalAdvance(field.text()) <= field.contentsRect().width() + 1
                assert not any(bounds.intersects(other) for other in occupied)
                occupied.append(bounds)
        assert len(columns) == 1

        # 轮询时原地更新装备和生死状态，保留手动滚动位置。
        scroll.verticalScrollBar().setValue(0)
        player = replace(state.player, item_ids=(), is_dead=True, respawn_timer=3)
        c._apply_snapshot(MatchSnapshot("InProgress", live_match=replace(state, player=player)))
        app.processEvents()
        assert rows[0].status.text() == "3s"
        assert rows[0].inventory.itemAt(0).widget().text() == "暂无装备"
        assert scroll.verticalScrollBar().value() == 0
    finally:
        w.quit_application()
        app.processEvents()
