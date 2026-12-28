"""离屏运行完整桌面端。使用独立的设置、图标和战绩目录，中文 OCR 调用真实 WinRT。"""

import json
import os
import sys
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from threading import Event, current_thread, enumerate as threads, main_thread
from time import monotonic, sleep
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw, ImageFont

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QRect, QSize, QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QAbstractScrollArea, QApplication, QCheckBox, QLabel, QMessageBox, QPushButton, QSystemTrayIcon,
)

from hextech_aram.config import (
    APP_VERSION, ARAMHEX_LICENSE_URL, DEFAULT_UPDATE_SOURCE, FALLBACK_DIR, AppSettings,
)
from hextech_aram.data.repository import DataRepository
from hextech_aram.data.snapshot import ALL_FILES, ARAMHEX_FILES, STATIC_FILES
from hextech_aram.data.sync_service import PACKAGE_FORMAT
from hextech_aram.engine.recommender import REROLL_HINT
from hextech_aram.monitor import MatchSnapshot
from hextech_aram.models import BenchChampionInfo, ChampSelectState, LiveMatchState, LivePlayerState
from hextech_aram.ui.app_controller import AppController
from hextech_aram.ui.augment_copy import NO_SAMPLE, action_icon, action_text, card_comment, tier_text
from hextech_aram.ui.main_window import MainWindow, _CloseConfirmDialog
from hextech_aram.ui.overlay_window import OverlayWindow
from hextech_aram.ui.tasks import BackgroundTasks
from hextech_aram.ui.theme import IconLabel, apply_theme
from hextech_aram.ui.views.history_view import MatchDialog
from hextech_aram.updater import ReleaseInfo, UpdateError


@pytest.fixture(scope="module")
def app():
    application = QApplication.instance() or QApplication([])
    apply_theme(application)
    return application


def wait_for(condition, timeout=5):
    start = monotonic()
    while not condition():
        QApplication.processEvents()
        assert monotonic() - start < timeout, "后台任务或 Qt 刷新未按时完成"
        sleep(.01)
    QApplication.processEvents()


def visible_text(window):
    # 延迟合并的浮窗刷新会再投递一次布局事件。
    QApplication.processEvents()
    QApplication.processEvents()
    return " ".join(child.text() for child in window.findChildren(QLabel) if child.isVisible())


def has_best_icon(window):
    visible_text(window)
    return any(icon.isVisible() and icon.property("kind") == "best" and not icon.pixmap().isNull()
               for icon in window.findChildren(QLabel, "actionIcon"))


def click(button):
    if not button.isVisible():
        QApplication.processEvents()
    assert button.isEnabled() and button.isVisible(), button.text()
    QTest.mouseClick(button, Qt.LeftButton)
    QApplication.processEvents()


def settings_tab(w, index):
    if not w.settings_dialog.isVisible():
        click(w.settings_button)
    click(w.settings_view.tab_group.button(index))
    return w.settings_view


def demo_scene(w, index):
    click(settings_tab(w, 3).scene_buttons[index])


def make_controller(tmp_path, **kwargs):
    return AppController(settings_path=tmp_path / "settings.json", db_path=tmp_path / "test.db",
                         icon_dir=tmp_path / "icons", seed=123, **kwargs)


@pytest.fixture
def desktop(app, tmp_path, monkeypatch):
    # PySide 将插槽异常交给 sys.excepthook，确保它们也能使本测试失败。
    errors = []
    monkeypatch.setattr(sys, "excepthook", lambda kind, error, tb: errors.append(error))
    c = make_controller(tmp_path, offline=True, demo=True)
    overlay = OverlayWindow(c)
    window = MainWindow(c, overlay, register_hotkeys=False)
    try:
        window.show()
        overlay.show()
        app.processEvents()
        yield window
    finally:
        window.quit_application()
        app.processEvents()
        assert c.closed and not overlay.isVisible()
        assert not c._poll_timer.isActive() and not c._auto_timer.isActive()
        assert not any(t.name.startswith("hex-") for t in threads())
        assert c.ocr._process is None
        assert not errors


def test_distribution_settings_and_update_banner(desktop):
    w = desktop
    c, view = w.controller, w.settings_view
    settings_tab(w, 2)
    assert "源码运行版" in visible_text(view) and f"v{APP_VERSION}" in visible_text(view)
    assert not view.check_update_button.isEnabled() and not c._startup_timer.isActive()
    view.sync_interval.setValue(12)
    click(view.auto_sync_data)
    assert not view.sync_interval.isEnabled()
    assert not view.custom_data_base_url.isVisible()
    view.data_mirror.setCurrentIndex(view.data_mirror.findData("custom"))
    assert view.custom_data_base_url.isVisible()
    view.custom_data_base_url.setText("https://cdn.example.org/data/")
    view.custom_data_base_url.editingFinished.emit()
    view.update_source.setText("gitee:demo/project")
    view.update_source.editingFinished.emit()
    click(view.auto_check_app_update)
    settings = AppSettings.load(c.settings_path)
    assert not settings.auto_sync_data and settings.auto_sync_interval_hours == 12
    assert (settings.data_mirror, settings.custom_data_base_url) == ("custom", "https://cdn.example.org/data")
    assert not settings.auto_check_app_update and settings.update_source == "gitee:demo/project"
    view.update_source.setText("javascript://example.org")
    view.update_source.editingFinished.emit()
    assert "无效" in view.update_status.text()
    assert AppSettings.load(c.settings_path).update_source == "gitee:demo/project"
    banner = w.update_banner
    assert banner.isHidden()
    c.update_available.emit(ReleaseInfo("0.3.0", notes="优化下载速度"))
    assert banner.isVisible() and "v0.3.0" in visible_text(w) and "优化下载速度" in banner.summary.text()
    height = banner.height()
    click(banner.collapse)
    assert not banner.ignore.isVisible() and "优化下载速度" not in banner.summary.text()
    wait_for(lambda: banner.height() < height)
    click(banner.collapse)
    click(banner.ignore)
    assert banner.isHidden()
    assert AppSettings.load(c.settings_path).ignored_update_version == "0.3.0"


def test_update_preferences_and_local_zip_button(desktop, monkeypatch, tmp_path):
    from hextech_aram.ui.views import settings_view

    w, view, c = desktop, desktop.settings_view, desktop.controller
    w._resize_for_area(QRect(0, 0, 1920, 1080))
    w.resize(980, 640)
    settings_tab(w, 2)
    assert view.update_source.text() == DEFAULT_UPDATE_SOURCE
    assert (view.update_interval.minimum(), view.update_interval.maximum(), view.update_interval.value()) == (5, 1440, 30)
    view.update_interval.setValue(75)
    view.update_source.clear()
    view.update_source.editingFinished.emit()
    saved = AppSettings.load(c.settings_path)
    assert saved.update_source == "" and saved.app_update_check_minutes == 75
    click(view.reset_update_source)
    assert view.update_source.text() == AppSettings.load(c.settings_path).update_source == DEFAULT_UPDATE_SOURCE
    click(view.auto_check_app_update)
    assert not view.update_interval.isEnabled()
    # 离线时仍能选取本地包。源码模式只提示，不自动替换正在运行的源码。
    click(view.local_update_button)
    assert "绿色便携版" in w.message.text()
    paths = []
    selected = tmp_path / "绿色包.zip"
    monkeypatch.setattr(settings_view, "FROZEN", True)
    def install(path, *, confirm_unverified):
        assert confirm_unverified == view._confirm_unverified
        paths.append(path)

    monkeypatch.setattr(c, "install_local_update", install)
    for filename in ("", str(selected)):
        monkeypatch.setattr(settings_view.QFileDialog, "getOpenFileName", lambda *args: (filename, ""))
        click(view.local_update_button)
    assert paths == [selected]
    c.update_available.emit(ReleaseInfo("0.4.0", notes="新版说明"))
    visible_text(w)
    assert not w.update_banner.install.isEnabled() and "SHA-256" in w.update_banner.install.toolTip()
    for btn in (view.check_update_button, view.local_update_button, view.reset_update_source):
        scroll = view.tabs.currentWidget()
        scroll.ensureWidgetVisible(btn)
        viewport = scroll.viewport()
        assert viewport.rect().contains(btn.mapTo(viewport, btn.rect().bottomRight()))


def test_tray_releases_after_game_once_and_restores_window(app, tmp_path, monkeypatch):
    messages = []
    # 使用真实 Qt 信号，在离屏平台只替换系统托盘的显示操作。
    monkeypatch.setattr(QApplication, "platformName", lambda: "test")
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", lambda: True)
    monkeypatch.setattr(QSystemTrayIcon, "show", lambda tray: None)
    monkeypatch.setattr(QSystemTrayIcon, "showMessage", lambda tray, title, body: messages.append(body))
    c = make_controller(tmp_path, repo=DataRepository(tmp_path / "cache"),
                        settings=AppSettings(auto_sync_data=False, restore_main_on_game_end=False))
    monkeypatch.setattr(c, "_start_polling", lambda: None)
    monkeypatch.setattr(c, "request_icon", lambda *args: None)
    release = ReleaseInfo("0.4.0", notes="优化体验", sha256="a" * 64)
    monkeypatch.setattr(c.updater, "check_for_update", lambda source: release)
    w = MainWindow(c, register_hotkeys=False)
    try:
        w.show()
        app.processEvents()
        c._apply_snapshot(MatchSnapshot("InProgress"))
        assert not w.isVisible()
        c._startup_checks()
        wait_for(lambda: not c.update_busy)
        assert w.update_banner.isHidden() and not messages
        c._apply_snapshot(MatchSnapshot("EndOfGame"))
        assert messages == ["海克斯大乱斗助手发现新版本 v0.4.0，打开主窗口即可一键联网更新"]
        c._update_timer.timeout.emit()
        wait_for(lambda: not c.update_busy)
        assert len(messages) == 1
        w.tray.messageClicked.emit()
        assert w.isVisible() and w.update_banner.isVisible() and "v0.4.0" in visible_text(w)
        w.showMinimized()
        release = replace(release, version="0.4.1")
        c._update_timer.timeout.emit()
        wait_for(lambda: not c.update_busy)
        assert len(messages) == 2 and "v0.4.1" in messages[-1]
        w.tray.activated.emit(QSystemTrayIcon.DoubleClick)
        assert w.isVisible() and not w.isMinimized() and "v0.4.1" in visible_text(w)
        release = replace(release, version="0.4.2")
        c._update_timer.timeout.emit()
        wait_for(lambda: not c.update_busy)
        assert len(messages) == 2 and "v0.4.2" in visible_text(w)
    finally:
        w.quit_application()


def test_silent_startup_checks_and_manual_check_after_skip(app, tmp_path, monkeypatch):
    repo = DataRepository(tmp_path / "cache")
    now = datetime.now(timezone.utc)
    settings = AppSettings(last_data_sync_at=now.isoformat(), data_mirror="fastly",
                           update_source="author/project", ignored_update_version="0.3.0")
    c = make_controller(tmp_path, repo=repo, settings=settings)
    stamp = now.astimezone().isoformat(timespec="seconds")
    notices, changes, progress, releases, workers = [], [], [], [], []
    c.notice.connect(notices.append)
    c.data_changed.connect(lambda: changes.append(repo.snapshot))
    c.sync_progress.connect(lambda *args: progress.append(args))
    c.update_available.connect(releases.append)
    fresh = replace(repo.snapshot, bundle=replace(repo.bundle, meta=replace(repo.meta, is_fallback=False)))
    available = ReleaseInfo("0.3.0", notes="修复问题")

    def sync(report):
        workers.append(current_thread())
        assert c.sync_service.mirror == "fastly"
        report(1, 25, "正在读取清单")
        c.sync_service.last_snapshot = fresh
        return SimpleNamespace(patch="16.24", source_used="fastly", synced_at=stamp, all_cached=False)

    def check(source):
        workers.append(current_thread())
        assert source == "author/project"
        return available

    monkeypatch.setattr(c, "_start_polling", lambda: None)
    monkeypatch.setattr(c.sync_service, "sync", sync)
    monkeypatch.setattr(c.updater, "check_for_update", check)
    try:
        c.start(register_hotkeys=False)
        assert c._startup_timer.isActive() and c._startup_timer.interval() == 3000
        assert not c.sync_busy and not c.update_busy and c._sync_due()  # 兜底优先
        c._startup_timer.start(1)
        wait_for(lambda: changes and not c.update_busy)
        assert len(workers) == 2 and all(worker != main_thread() for worker in workers)
        assert not progress and not releases and "已跳过" in c.update_status
        assert notices == ["已自动同步最新数据（16.24，来源：fastly）"]
        assert changes == [fresh] and not repo.using_fallback
        assert AppSettings.load(c.settings_path).last_data_sync_at == stamp
        assert not c._sync_due()
        for previous in ("", (now - timedelta(hours=7)).isoformat(), "错误时间"):
            c.settings.last_data_sync_at = previous
            assert c._sync_due()
        c.check_app_update()
        wait_for(lambda: not c.update_busy)
        assert releases == [available] and c.available_update == available
        c.set_update_preferences(True, "other/author")
        assert c.available_update is None and not AppSettings.load(c.settings_path).ignored_update_version
    finally:
        c.shutdown()


def test_silent_cache_hit_and_failure_do_not_interrupt(app, tmp_path, monkeypatch):
    c = make_controller(tmp_path, repo=DataRepository(tmp_path / "cache"), settings=AppSettings(update_source=""))
    notices, progress = [], []
    c.notice.connect(notices.append)
    c.sync_progress.connect(lambda *args: progress.append(args))
    snapshot = c.repo.snapshot

    def sync(report):
        report(1, 25, "读取清单")
        if c.settings.last_data_sync_at:
            raise OSError("镜像超时")
        c.sync_service.last_snapshot = snapshot
        return SimpleNamespace(synced_at="2026-10-08T11:00:00Z", all_cached=True)

    monkeypatch.setattr(c.sync_service, "sync", sync)
    try:
        c._startup_checks()
        wait_for(lambda: not c.sync_busy)
        assert not notices and not progress and c.settings.last_data_sync_at
        c._startup_checks()
        wait_for(lambda: not c.sync_busy)
        assert len(notices) == 1 and "继续使用当前数据" in notices[0] and not progress
        assert c.repo.snapshot is snapshot and not QApplication.activeModalWidget()
        c.settings.update_source = "abc/xyz"
        for c.offline, c.demo, enabled in ((True, False, True), (False, True, True), (False, False, False)):
            c.settings.auto_check_app_update = c.settings.auto_sync_data = enabled
            c._startup_checks()
            assert not c.update_busy and not c.sync_busy
    finally:
        c.shutdown()


def test_manual_update_progress_and_source_download(app, tmp_path, monkeypatch):
    c = make_controller(tmp_path, repo=DataRepository(tmp_path / "cache"), demo=True)
    monkeypatch.setattr(c, "request_icon", lambda *args: None)
    version = ReleaseInfo("0.4.0", notes="支持更新", download_url="https://example.org/win64.zip",
                          sha256="a" * 64)
    w = MainWindow(c, register_hotkeys=False)
    w.show()
    settings_tab(w, 2)
    view, banner = w.settings_view, w.update_banner
    downloaded, gate = [], Event()
    c.update_downloaded.disconnect(banner._downloaded)
    c.update_downloaded.connect(downloaded.append)
    monkeypatch.setattr(c.updater, "check_for_update", lambda source: version)

    def download(release, *, progress_cb, stopping):
        assert release is version and current_thread() != main_thread() and stopping is c.tasks.stopping
        progress_cb(50, 100, "正在下载")
        gate.wait(4)
        return tmp_path / "win64.zip"

    def confirm():
        dialog = QApplication.activeModalWidget()
        if isinstance(dialog, QMessageBox):
            next(b for b in dialog.buttons() if b.text() == "下载绿色版").click()

    monkeypatch.setattr(c.updater, "download_update", download)
    try:
        app.processEvents()
        assert not c._startup_timer.isActive()  # 演练启动时禁止自动联网检查
        view.update_source.setText("owner/repo")
        click(view.check_update_button)
        wait_for(lambda: banner.isVisible() and not c.update_busy)
        QTimer.singleShot(0, confirm)
        click(banner.install)
        wait_for(lambda: banner.progress.value() == 50)
        assert not view.check_update_button.isEnabled() and not banner.ignore.isEnabled()
        gate.set()
        wait_for(lambda: not c.update_busy)
        assert downloaded == [tmp_path / "win64.zip"] and banner.progress.isHidden()

        def fail(*args, **kwargs):
            raise UpdateError("SHA-256 校验失败")

        monkeypatch.setattr(c.updater, "download_update", fail)
        c.download_update(version)
        wait_for(lambda: not c.update_busy)
        assert len(downloaded) == 1 and "校验失败" in w.message.text()
    finally:
        gate.set()
        w.quit_application()


@pytest.mark.parametrize("launch_fails", [False, True])
def test_portable_download_only_quits_after_script_started(app, tmp_path, monkeypatch, launch_fails):
    from hextech_aram.ui import app_controller

    c = make_controller(tmp_path, repo=DataRepository(tmp_path / "cache"), demo=True)
    release = ReleaseInfo("0.3.0", download_url="https://example.org/portable.zip", sha256="a"*64)
    events = []
    script = tmp_path / "data/updates/apply_update.ps1"
    archive = tmp_path / "data/updates/test.zip"

    def stage(path, folder, pid, *, expected_sha256, stopping):
        assert path == archive and folder == tmp_path and pid == os.getpid()
        assert expected_sha256 == release.sha256 and stopping is c.tasks.stopping
        assert current_thread() != main_thread()
        events.append("stage")
        return script

    def launch(path):
        assert path == script and current_thread() != main_thread()
        assert c.orchestrator._writes_paused
        events.append("launch")
        if launch_fails:
            raise UpdateError("脚本启动失败")

    monkeypatch.setattr(app_controller, "FROZEN", True)
    monkeypatch.setattr(app_controller, "APP_DIR", tmp_path)
    monkeypatch.setattr(app_controller, "QCoreApplication", SimpleNamespace(quit=lambda: events.append("quit")))
    monkeypatch.setattr(app_controller, "launch_updater_script", launch)
    monkeypatch.setattr(c.updater, "download_update", lambda *args, **kwargs: archive)
    monkeypatch.setattr(c.updater, "stage_and_apply_portable_update", stage)
    try:
        c.download_update(release)
        wait_for(lambda: "quit" in events or not c.update_busy)
        if launch_fails:
            assert events == ["stage", "launch"] and not c.update_busy
            assert "脚本启动失败" in c.update_status
        else:
            assert events == ["stage", "launch", "quit"]
    finally:
        c.shutdown()


def test_swap_badges_match_in_selection_and_overlay(desktop, monkeypatch):
    c = desktop.controller
    heroes = c.repo.bundle.bands["all"].heroes
    # 蒙多与当前英雄胜率持平但能补前排，杰斯胜率略低，艾希的阵容加成不足以抵消胜率差。
    monkeypatch.setitem(heroes, 36, replace(heroes[36], win_rate=heroes[1].win_rate))
    state = ChampSelectState(1, (99, 25, 30, 63), tuple(BenchChampionInfo(i) for i in (36, 126, 22)))
    c._apply_snapshot(MatchSnapshot("ChampSelect", champ_select=state))
    assert [rec.target_hero_id for rec in c.champ_advice.bench] == [36, 126, 22]
    badges = ["必换", "可补", "留着"]
    for window in (desktop.match_view.champ_view, desktop.overlay):
        text = visible_text(window)
        assert all(name in text for name in badges)
        rows = [w for w in window.findChildren(QLabel) if w.isVisible() and w.text() in badges]
        assert [w.text() for w in rows] == badges
        assert len({w.styleSheet() for w in rows}) == 3


def test_overlay_distinguishes_low_and_missing_samples(desktop, monkeypatch):
    c = desktop.controller
    c.set_hero(1)
    stat = replace(c.repo.get_hero_augments(1)[0], games=2, wins=1, win_rate=.5, low_sample=True)
    monkeypatch.setitem(c.repo.bundle.bands["all"].hero_augments, 1, [stat])
    # 本英雄和全英雄都缺样本时，才应保留原来的神秘卡提示。
    monkeypatch.setattr(c.recommender, "list_global_augments", lambda **kwargs: [])
    c.set_candidates((stat.augment_id, 1001))
    for surface in (desktop.match_view.picker_view, desktop.overlay):
        text = visible_text(surface)
        assert "样本不多，像开盲盒~" in text and "第 2 名" not in text
        assert "神秘卡" in text and "本分段暂无数据" in text and "神秘盲盒" in text


def test_augment_badges_comments_and_reroll_match_both_windows(desktop, monkeypatch):
    c = desktop.controller
    c.set_hero(1)
    picker, overlay = desktop.match_view.picker_view, desktop.overlay
    ids = (3081, 1002, 1001)
    c.set_candidates(ids)
    assert "海克斯小军师" in visible_text(overlay)
    assert "风暴狂涌" in visible_text(picker) and "风暴狂涌" in visible_text(overlay)
    assert any(r.action_label == "首选" for r in c.recommendations)

    def check_cards():
        for surface, alternative in ((picker, "选它"), (overlay, "选这个")):
            visible_text(surface)
            assert len(surface.confirm_buttons) == len(c.recommendations)
            for rec, button in zip(c.recommendations, surface.confirm_buttons):
                assert button.text() == ("就它啦" if rec.action_label == "首选" else alternative)
                panel = button.parentWidget()
                texts = {field.text() for field in panel.findChildren(QLabel) if field.isVisible()}
                assert {action_text(rec), card_comment(rec), tier_text(rec) or NO_SAMPLE} <= texts
                icon = panel.findChild(QLabel, "actionIcon")
                assert icon.isVisible() and icon.property("kind") == action_icon(rec)
                assert icon.width() == icon.height() == 16 and not icon.pixmap().isNull()
                assert all(reason in panel.toolTip() for reason in rec.reasons)
                assert ("联动装" in texts) == bool(rec.linked_items)
                if rec.linked_items:
                    linked = next(i for i in panel.findChildren(IconLabel) if i.kind == "item")
                    assert all(i.name in linked.toolTip() for i in rec.linked_items)

    check_cards()
    base = c.repo.get_hero_augments(1)[0]
    weak = [replace(base, augment_id=aid, wins=150, games=700, win_rate=150 / 700) for aid in ids]
    monkeypatch.setitem(c.repo.bundle.bands["all"].hero_augments, 1, weak)
    c.set_candidates(ids)
    assert c.recommendations[0].is_best and all(r.action_label == "建议重随" for r in c.recommendations)
    check_cards()
    for surface in (picker, overlay):
        assert visible_text(surface).count(REROLL_HINT) == 1
    c.set_candidates(ids[:2])
    for surface in (picker, overlay):
        assert REROLL_HINT not in visible_text(surface)


def test_selection_and_tier_table_use_same_source_route(desktop):
    c = desktop.controller
    c._apply_snapshot(MatchSnapshot("Disconnected"))
    assert "TOP 5" in visible_text(desktop.match_view.idle)
    c._apply_snapshot(MatchSnapshot("ChampSelect", champ_select=ChampSelectState(1)))
    builds = c.repo.get_core_builds(1)
    assert builds[0].items != max(builds, key=lambda b: b.games).items
    for page in (desktop.match_view.champ_view, desktop.tier_view):
        if page is desktop.tier_view:
            click(desktop.nav_buttons[1])
            page.show_hero(1)
            assert "优先前 5%" in visible_text(page)
        else:
            assert any("优先前 5%" in field.toolTip() for field in page.findChildren(QLabel))
        items = [w.ident for w in page.findChildren(IconLabel) if w.isVisible() and w.kind == "item"]
        assert tuple(items[:3]) == builds[0].items


def test_navigation_render_overlay_and_settings(desktop):
    w = desktop
    c, overlay = w.controller, w.overlay
    assert w.stack.count() == len(w.nav_buttons) == 3
    assert overlay.isWindow() and overlay.windowFlags() & Qt.WindowStaysOnTopHint
    for index, title in enumerate(("对局", "榜单", "战绩")):
        click(w.nav_buttons[index])
        page = w.pages[index]
        assert w.stack.currentIndex() == index and page.isVisible()
        assert w.nav_buttons[index].text() == title
        image = page.grab()
        assert image.width() == 360 and image.height() > 480 and not image.isNull()
    assert "CC BY-NC 4.0" in visible_text(settings_tab(w, 3))
    assert not w.settings_view.sync_button.isEnabled()
    overlay.slider.setValue(71)
    assert w.settings_view.opacity.value() == 71
    w.settings_view.opacity.setValue(82)
    assert overlay.slider.value() == 82
    assert AppSettings.load(c.settings_path).overlay_opacity == .82
    click(overlay.collapse_button)
    assert not overlay.body.isVisible() and overlay.width() == 304 and 36 <= overlay.height() <= 40
    click(overlay.collapse_button)
    assert overlay.body.isVisible()
    start = overlay.pos()
    QTest.mousePress(overlay.bar, Qt.LeftButton, pos=QPoint(10, 10))
    QTest.mouseMove(overlay.bar, QPoint(25, 30))
    QTest.mouseRelease(overlay.bar, Qt.LeftButton, pos=QPoint(25, 30))
    assert overlay.pos() == start + QPoint(15, 20)
    click(settings_tab(w, 0).overlay_button)
    assert not overlay.isVisible()
    c.toggle_overlay.emit()
    assert overlay.isVisible() and w.settings_view.overlay_button.isChecked()
    click(settings_tab(w, 1).calibrate_button)
    assert w.calibrator.isVisible() and not overlay.isVisible() and not w.isVisible()
    QTest.keyClick(w.calibrator, Qt.Key_Escape)
    assert w.isVisible() and overlay.isVisible() and w.calibrator is None


def test_full_card_calibration_stays_on_client_after_show(desktop, app, monkeypatch):
    from hextech_aram.monitor import window_tracker

    client = window_tracker.WindowRect(100, 100, 600, 360)
    monkeypatch.setattr(window_tracker, "find_lol_game_window", lambda: (22, client, False))
    desktop.calibrate(titles=False)
    app.processEvents()
    dialog = desktop.calibrator
    assert dialog.isVisible() and not dialog.isFullScreen()
    assert dialog.geometry() == QRect(100, 100, 600, 360)
    dialog.reject()


@pytest.mark.parametrize("width,height", [(384, 630), (760, 630), (356, 540)])
def test_compact_layout_all_pages(desktop, app, width, height):
    w = desktop
    w._resize_for_area(QRect(0, 0, 1920, 1080))
    assert w.minimumSize().shrunkBy(w.contentsMargins()) == QSize(356, 540)
    w.resize(QSize(width, height).grownBy(w.contentsMargins()))
    for index, page in enumerate((w.match_view, w.match_view, *w.pages)):
        if index < 3:
            demo_scene(w, index)
        w.navigate(max(0, index - 2))
        for _ in range(3):
            app.processEvents()
        assert w.centralWidget().size() == QSize(width, height)
        assert not w.grab().isNull() and not w.overlay.grab().isNull()
        assert w.overlay.width() == 304
        assert w.stack.currentWidget() is page
        assert page.width() == width - 24
        if height == 630 and index < 3:
            assert w.match_view.currentWidget().verticalScrollBar().maximum() == 0
        # 允许说明或较长列表纵向滚动，页面、表格和外框均无需横向滚动。
        for area in w.findChildren(QAbstractScrollArea):
            if area.isVisible():
                assert area.horizontalScrollBar().maximum() == 0, (index, area)
        for surface in (w, w.overlay):
            for kind in (QLabel, QPushButton, QCheckBox):
                for item in surface.findChildren(kind):
                    if not item.isVisible() or not item.text():
                        continue
                    assert item.width() > 0 and item.height() > 0
                    assert item.parentWidget().rect().contains(item.geometry()), (index, item.text())
                    if isinstance(item, QLabel) and item.wordWrap():
                        assert item.heightForWidth(item.width()) <= item.height() + 1, item.text()
                    elif not isinstance(item, QLabel) or item.textFormat() == Qt.PlainText:
                        assert item.fontMetrics().horizontalAdvance(item.text()) <= (
                            item.contentsRect().width() + 1), (index, item.text())


def test_f10_remembers_visible_windows_and_demo_never_hides(desktop):
    w, o, c = desktop, desktop.overlay, desktop.controller
    c.demo_live()
    assert w.isVisible() and o.isVisible() and "F10" in w.hide_button.toolTip()
    for main, overlay in ((True, True), (False, True), (True, False)):
        w.setVisible(main)
        o.setVisible(overlay)
        if main:
            click(w.hide_button)
        else:
            c.hide_all_requested.emit()
        assert not w.isVisible() and not o.isVisible() and not c.closed
        c.hide_all_requested.emit()
        assert (w.isVisible(), o.isVisible()) == (main, overlay)
    w.hide()
    w.tray_hide.trigger()
    assert w.isVisible() and not o.isVisible()


def test_real_game_hidden_manual_ocr_and_settlement(desktop, monkeypatch):
    w, o, c = desktop, desktop.overlay, desktop.controller
    monkeypatch.setattr(c, "_start_polling", lambda: None)
    c.set_demo(False)
    c._apply_snapshot(MatchSnapshot("ChampSelect", champ_select=ChampSelectState(103)))
    assert w.isVisible()
    c._apply_snapshot(MatchSnapshot("InProgress", live_match=LiveMatchState(LivePlayerState(103))))
    assert not w.isVisible() and not o.isVisible() and c.main_window_hidden
    c.hide_all_requested.emit()
    assert not w.isVisible() and o.isVisible()
    click(o.collapse_button)
    c.hide_all_requested.emit()
    seen = []
    c.show_overlay_requested.connect(lambda: seen.append(w.isVisible()))
    monkeypatch.setattr("hextech_aram.ui.tasks.capture_screen", lambda: Image.new("L", (400, 225)))
    names = iter(["尖端发明家", "泰坦的坚决", "珠光护手"])
    monkeypatch.setattr(c.ocr, "recognize_lines", lambda _: [])
    monkeypatch.setattr(c.ocr, "recognize_cards_fast", lambda cards, matcher: [""] * len(cards))
    monkeypatch.setattr(c.ocr, "recognize_image", lambda _: next(names))
    c.hotkeys.actions[0]()
    wait_for(lambda: not c.ocr_busy)
    assert seen == [False] and not w.isVisible() and o.isVisible() and not o.collapsed
    assert len(c.recommendations) == 3 and has_best_icon(o)
    c._apply_snapshot(MatchSnapshot("InProgress"))
    assert o.isVisible()
    c._apply_snapshot(MatchSnapshot("EndOfGame"))
    assert w.isVisible() and not c.main_window_hidden
    c.set_visibility_preference("show_overlay_on_game_start", True)
    o.hide()
    c._apply_snapshot(MatchSnapshot("GameStart"))
    assert not w.isVisible() and o.isVisible()
    c._apply_snapshot(MatchSnapshot("ChampSelect"))
    assert w.isVisible()


@pytest.mark.parametrize("choice, remember", [
    ("tray", False), ("tray", True), ("exit", False), ("exit", True),
    ("cancel", True), ("escape", False), ("quit_requested", True),
])
def test_close_prompt_choices_and_shutdown_during_prompt(desktop, app, choice, remember):
    w, c = desktop, desktop.controller
    assert c.settings.close_action == "ask"
    opened = []

    def answer():
        dialog = app.activeModalWidget()
        try:
            assert isinstance(dialog, _CloseConfirmDialog)
            assert dialog.windowTitle() == "关闭海克斯大乱斗助手"
            assert "想把助手最小化到系统托盘继续后台监控，还是直接退出程序呢？" in visible_text(dialog)
            assert dialog.remember.text() == "记住我的选择（可在设置中随时改回每次询问）"
            assert not dialog.remember.isChecked()
            if remember:
                QTest.mouseClick(dialog.remember, Qt.LeftButton)
            buttons = {button.text(): button for button in dialog.findChildren(QPushButton)}
            assert set(buttons) == {"最小化到托盘", "直接退出", "取消"}
            if choice == "escape":
                QTest.keyClick(dialog, Qt.Key_Escape)
            elif choice == "quit_requested":
                c.quit_requested.emit()
            else:
                name = {"tray": "最小化到托盘", "exit": "直接退出", "cancel": "取消"}[choice]
                QTest.mouseClick(buttons[name], Qt.LeftButton)
            opened.append(True)
        finally:
            if dialog and dialog.isVisible():
                dialog.reject()

    QTimer.singleShot(0, answer)
    w.close()
    assert opened
    assert w.isVisible() is (choice in ("cancel", "escape"))
    assert c.closed is (choice in ("exit", "quit_requested"))
    expected = choice if remember and choice in ("tray", "exit") else "ask"
    assert w.settings_view.close_action_combo.currentData() == c.settings.close_action == expected
    assert AppSettings.load(c.settings_path).close_action == expected


@pytest.mark.parametrize("source", ["quit_application", "settings", "closed"])
def test_explicit_quit_skips_close_prompt(desktop, monkeypatch, source):
    w = desktop
    monkeypatch.setattr(_CloseConfirmDialog, "exec", lambda _: pytest.fail("主动退出不应弹窗"))
    if source == "closed":
        w.controller.shutdown()
        w.close()
    elif source == "settings":
        click(settings_tab(w, 0).quit_button)
    else:
        w.quit_application()
    assert w.controller.closed and not w.isVisible() and not w.overlay.isVisible()


def test_close_to_tray_toggle_preferences_and_exit(desktop):
    w, c = desktop, desktop.controller
    c.set_close_action("tray")
    w.overlay.hide()
    w.close()
    assert not w.isVisible() and not c.closed
    w._tray_activated(QSystemTrayIcon.DoubleClick)
    assert w.isVisible()
    w.tray_auto_hide.trigger()
    assert not c.settings.hide_main_on_game_start
    assert not w.settings_view.hide_main_on_game_start.isChecked()
    click(settings_tab(w, 0).hide_main_on_game_start)
    assert w.tray_auto_hide.isChecked()
    w.tray_overlay.trigger()
    assert w.overlay.isVisible()
    w.close()
    w.tray_menu.actions()[-1].trigger()
    assert c.closed and not w.overlay.isVisible()


def test_tray_exit_ends_event_loop_while_hidden(desktop, app):
    w = desktop
    timer = QTimer(singleShot=True, interval=2500)
    timer.timeout.connect(lambda: app.exit(1))
    timer.start()
    w.toggle_hide_all()
    QTimer.singleShot(0, w.tray_menu.actions()[-1].trigger)
    try:
        assert app.exec() == 0
        assert w.controller.closed and not w.isVisible() and not w.overlay.isVisible()
    finally:
        timer.stop()


def test_hidden_empty_manual_ocr_shows_retry_hint(desktop, monkeypatch):
    w, c = desktop, desktop.controller
    w.toggle_hide_all()
    monkeypatch.setattr("hextech_aram.ui.app_controller.recognize_cards",
                        lambda *args: c.matcher.match_card_texts(["", "", ""]))
    c.request_ocr("空白截图.png")
    wait_for(lambda: not c.ocr_busy)
    assert not w.isVisible() and "没瞅见海克斯" in visible_text(w.overlay)
    assert "主窗口校准" in w.overlay.ocr_feedback.text() and "再试一次" in w.message.text()
    c.demo_draw()
    assert "没瞅见海克斯" not in visible_text(w.overlay)


@pytest.mark.parametrize("visibility", ["hidden", "visible", "dismissed"])
def test_manual_ocr_failure_with_old_buttons_shows_feedback_unless_dismissed(desktop, monkeypatch, visibility):
    w, c = desktop, desktop.controller
    matches = c.matcher.match_card_texts(["尖端发明家", "泰坦的坚决", "珠光护手"])
    pending = []
    monkeypatch.setattr(c.tasks, "submit", lambda group, work, done: pending.append(done))
    c.request_ocr("first.png")
    pending.pop()(matches, None)
    visible_text(w.overlay)
    assert c.candidate_origin == "f8" and len(w.overlay.confirm_buttons) == 3
    if visibility != "visible":
        w.toggle_hide_all()
        assert c.main_window_hidden and not w.overlay.isVisible()
    c.request_ocr("second.png")
    if visibility == "dismissed":
        c.dismiss_ocr_overlay()
    pending.pop()(None, RuntimeError("OCR 服务超时"))
    assert not c.has_offer and not c.recommendations
    assert not w.overlay.confirm_buttons and not w.match_view.picker_view.confirm_buttons
    assert "OCR 服务超时" in w.message.toolTip()
    assert w.overlay.isVisible() == (visibility != "dismissed")
    if visibility != "dismissed":
        assert "识图卡住" in visible_text(w.overlay) and w.overlay.ocr_feedback.isVisible()


@pytest.mark.parametrize("count", [1, 2, 3])
def test_untracked_ocr_navigates_to_named_picker_and_suppresses_live_top_four(desktop, monkeypatch, count):
    from hextech_aram.ocr import AugmentMatcher

    w, c = desktop, desktop.controller
    view, picker = w.match_view, w.match_view.picker_view
    extra = ["心灵净化", "雪球扭蛋机", "卡皮巴拉空投"]
    names = extra[:count] + ["尖端发明家", "泰坦的坚决", "珠光护手"][count:]
    matches = AugmentMatcher(c.repo.get_all_augments(), extra).match_card_texts(names)
    monkeypatch.setattr(c.tasks, "submit", lambda group, work, done: done(matches, None))
    w.navigate(1)
    assert c.phase == "ChampSelect"
    c.request_ocr("frame.png")
    assert w.stack.currentIndex() == 0 and view.currentIndex() == 2
    assert c.has_offer and [field.text() for field in picker.inputs] == names
    assert len(picker.confirm_buttons) == len(c.candidate_ids) == 3 - count
    assert "海克斯小军师" in visible_text(w.overlay)
    assert len(w.overlay.confirm_buttons) == 3 - count
    panels = [picker.cards.itemAt(i).widget() for i in range(picker.cards.count())]
    assert len(panels) == 3
    for side, name in zip("左中右", extra[:count]):
        panel, = [panel for panel in panels if name in visible_text(panel)]
        assert {name, side, "神秘卡"} <= {label.text() for label in panel.findChildren(QLabel)}
        assert panel.findChild(QLabel, "actionIcon").property("kind") == "mystery"
        assert "暂无统计" in visible_text(panel) and not panel.findChildren(QPushButton)
    c.demo_live()
    assert view.live_view.top_augments.isVisible()
    c.request_ocr("frame.png")
    assert not view.live_view.top_augments.isVisible()
    picker.inputs[2].setText("珠")
    assert c.candidate_slots[0].name == names[0] and c.candidate_origin == "manual"
    c.set_candidates(())
    assert view.live_view.top_augments.isVisible()


def test_ocr_error_keeps_long_diagnostics_in_tooltips(desktop, monkeypatch):
    c = desktop.controller
    error = RuntimeError("Windows OCR 服务未响应，请检查本机系统简体中文识别功能。")
    monkeypatch.setattr(c.tasks, "submit", lambda group, work, done: done(None, error))
    c.request_ocr("frame.png")
    for field in (desktop.message, desktop.settings_view.feedback):
        assert field.text() == "咦，识图卡住啦，试试手动快搜~"
        assert str(error) in field.toolTip()


def test_hide_all_preserves_pending_match_edits(desktop, app):
    w = desktop
    w.navigate(2)
    w.history_view.add_action.trigger()
    dialog = app.activeModalWidget()
    assert isinstance(dialog, MatchDialog)
    dialog.notes.setPlainText("对局备注草稿")
    w.controller.hide_all_requested.emit()
    assert not dialog.isVisible() and not w.isVisible() and not w.overlay.isVisible()
    w.controller.hide_all_requested.emit()
    assert dialog.isVisible() and dialog.notes.toPlainText() == "对局备注草稿"
    dialog.reject()


def test_settings_reload_three_keys_and_disable_close_to_tray(desktop):
    w, c = desktop, desktop.controller
    view = settings_tab(w, 1)
    for edit, text in ((view.ocr_hotkey, "Alt+Q"), (view.overlay_hotkey, "Alt+W"),
                       (view.hide_hotkey, "Ctrl+Shift+X")):
        edit.setText(text)
        QTest.keyClick(edit, Qt.Key_Return)
    settings = AppSettings.load(c.settings_path)
    assert (settings.ocr_hotkey, settings.overlay_hotkey, settings.hide_hotkey) == (
        "Alt+Q", "Alt+W", "Ctrl+Shift+X")
    assert "Ctrl+Shift+X" in w.keys.text() and "Ctrl+Shift+X" in w.tray_hide.text()
    view.hide_hotkey.setText("alt + W")
    QTest.keyClick(view.hide_hotkey, Qt.Key_Return)
    assert "相同" in view.hotkey_hint.text()
    assert AppSettings.load(c.settings_path).hide_hotkey == "Ctrl+Shift+X"
    combo = settings_tab(w, 0).close_action_combo
    combo.setCurrentIndex(combo.findData("exit"))
    assert not AppSettings.load(c.settings_path).close_to_tray
    w.close()
    assert c.closed and not w.overlay.isVisible()


def test_band_changes_table_and_ranking(desktop):
    w = desktop
    c = w.controller
    demo_scene(w, 1)
    click(w.nav_buttons[1])
    table = w.tier_view.table
    assert table.rowCount() == 173
    values = []
    for band in ("all", "high", "casual"):
        w.band_actions[band].trigger()
        assert c.repo.band == band
        row = next(i for i in range(173) if table.item(i, 0).data(Qt.UserRole) == c.hero_id)
        expected = c.repo.get_hero(c.hero_id, band)
        assert table.item(row, 3).text() == f"{expected.win_rate:.2%}"
        assert w.match_view.picker_view.baseline.text().endswith(table.item(row, 3).text())
        assert c.recommendations == c.recommender.recommend_augments(c.hero_id, c.candidate_ids, band=band)
        values.append((table.item(row, 3).text(), tuple(r.score for r in c.recommendations)))
        value = f"{c.recommendations[0].smoothed_win_rate:.1%}"
        wait_for(lambda: value in visible_text(w.overlay))
    assert all(len(set(series)) == 3 for series in zip(*values))
    assert AppSettings.load(c.settings_path).band == "casual"
    view = w.tier_view
    for text in ("亚索", "疾风剑豪", "yasuo"):
        view.search.setText(text)
        assert view.table.rowCount() == 1 and view.selected_id == 157
    view.role_combo.setCurrentIndex(view.role_combo.findData("Support"))
    assert not view.table.rowCount() and not view.simulate_button.isEnabled()
    view.role_combo.setCurrentIndex(0)
    QTest.keyClick(view.search, Qt.Key_Return)
    click(view.simulate_button)
    assert c.hero_id == 157 and w.stack.currentIndex() == 0 and len(c.recommendations) == 3


def test_all_demo_scenes_and_confirm_from_overlay(desktop):
    w = desktop
    c, o = w.controller, w.overlay
    demo_scene(w, 0)
    assert c.phase == "ChampSelect" and len(c.champ_advice.bench) == 5
    assert "缺前排" in visible_text(w) and "候补池推荐" in visible_text(o)
    click(settings_tab(w, 3).scenarios["marksman"])
    assert c.champ_advice.composition["Marksman"] == 5
    click(settings_tab(w, 3).scenarios["balanced"])
    assert not c.champ_advice.weaknesses
    demo_scene(w, 1)
    assert "海克斯三选一" in visible_text(w) and has_best_icon(o)
    for rarity in ("prismatic", "gold", "silver"):
        w.match_view.picker_view.rarity_combo.setCurrentIndex(w.match_view.picker_view.rarity_combo.findData(rarity))
        click(w.match_view.picker_view.draw_button)
        assert len(c.recommendations) == 3
        assert {c.repo.get_augment(a).rarity for a in c.candidate_ids} == {rarity}
    aid = c.recommendations[0].augment_id
    click(o.confirm_buttons[0])
    assert c.picked_ids == (aid,) and not c.recommendations
    assert w.message.text() == f"拿下啦！本局已选「{c.repo.get_augment(aid).name}」~"
    demo_scene(w, 2)
    assert c.phase == "InProgress" and c.live_match.player.augment_ids == (aid,)
    assert len(c.live_match.allies) == 4 and len(c.live_match.enemies) == 5
    click(w.match_view.live_view.team_button)
    assert "敌方威胁" in visible_text(w) and "复活" in visible_text(w)
    assert "下一件" in visible_text(o) and c.build_advice.next_item
    click(settings_tab(w, 3).scenarios["tank"])
    assert c.build_advice.threats.frontline == 5
    click(settings_tab(w, 3).scenarios["healing"])
    assert c.build_advice.threats.healing == 5
    demo_scene(w, 3)
    assert c.phase == "EndOfGame" and "模拟结算" in visible_text(o)
    assert "模拟结算" in visible_text(w.match_view.live_view)
    assert c.last_record.player.augment_ids == (aid,) and not c.store.list_matches()


def test_manual_search_rank_and_remove(desktop):
    w = desktop
    c, view = w.controller, w.match_view.picker_view
    demo_scene(w, 1)
    c.set_candidates(())
    click(w.match_view.live_view.quick_button)
    ids = [s.augment_id for s in c.repo.get_hero_augments(c.hero_id)[:3]]
    ranked = c.recommender.recommend_augments(c.hero_id, ids)
    for i, rec in enumerate(reversed(ranked)):
        name = c.repo.get_augment(rec.augment_id).name
        field = view.inputs[i]
        field.setFocus()
        field.setText(name[:2])
        field.textEdited.emit(name[:2])
        assert name in field.options.stringList()
        field.setText(name)
        assert len(view.confirm_buttons) == i + 1
    assert c.recommendations == ranked and ranked[0].is_best
    assert has_best_icon(w) and has_best_icon(w.overlay)
    click(view.confirm_buttons[0])
    assert c.picked_ids == (ranked[0].augment_id,) and not c.candidate_ids
    assert all(not f.text() for f in view.inputs)
    assert c.repo.get_augment(c.picked_ids[0]).name in view.picked_layout.itemAt(0).widget().text()
    click(view.picked_layout.itemAt(0).widget())
    assert not c.picked_ids
    view.inputs[1].setText(c.repo.get_augment(ids[1]).name)
    click(view.confirm_buttons[0])
    click(view.clear_button)
    assert not c.picked_ids


def test_real_three_card_ocr_updates_ui_and_reaps_worker(desktop, tmp_path, monkeypatch):
    c = desktop.controller
    c.set_hero(103)
    names = ["尖端发明家", "泰坦的坚决", "珠光护手"]
    fonts = Path(os.environ["WINDIR"]) / "Fonts"
    font = ImageFont.truetype(str(next(f for f in (fonts/"msyh.ttc", fonts/"simhei.ttf") if f.exists())), 48)
    image = Image.new("RGB", (1920, 1080), "white")
    draw = ImageDraw.Draw(image)
    for name, (x, y, width, height) in zip(names, c.settings.ocr_regions):
        draw.text(((x + width / 2) * image.width, (y + height / 2) * image.height),
                  name, anchor="mm", font=font, fill="black")
    path = tmp_path / "三张海克斯.png"
    image.save(path)
    received = []
    c.ocr_finished.connect(received.append)
    calls = []
    original = c.ocr.recognize_image

    def observe(card):
        calls.append(current_thread())
        return original(card)

    monkeypatch.setattr(c.ocr, "recognize_image", observe)
    c.request_ocr(path)
    assert c.ocr_busy
    wait_for(lambda: not c.ocr_busy, timeout=25)
    assert received, desktop.message.text()
    assert [m.name for m in received[0]] == names
    assert len(calls) >= 3 and all(t != main_thread() for t in calls)
    assert [f.text() for f in desktop.match_view.picker_view.inputs] == names
    assert c.recommendations[0].is_best and len(c.recommendations) == 3
    assert all(name in visible_text(desktop.match_view.picker_view) for name in names)
    assert has_best_icon(desktop.overlay)
    assert desktop.message.text() == "叮咚~ 认出 3 / 3 张海克斯啦！"
    worker = c.ocr._process
    assert worker.poll() is None
    desktop.quit_application()
    assert c.ocr._process is None and worker.poll() is not None


def test_history_dialogs_summary_and_delete(desktop, app):
    w = desktop
    c, view = w.controller, w.history_view
    demo_scene(w, 3)
    click(w.nav_buttons[2])
    view.demo_action.trigger()
    assert view.kpis["games"].text() == "1" and view.kpis["win_rate"].text() == "100.00%"
    assert view.hero_table.rowCount() == 1 and view.augment_table.rowCount() > 0
    record = view.records[0]
    extra = next(a for a in c.repo.get_all_augments() if a.augment_id not in record.player.augment_ids)

    def edit():
        dialog = app.activeModalWidget()
        if isinstance(dialog, MatchDialog):
            dialog.notes.setPlainText("等闪现再开团")
            dialog.augment.setCurrentIndex(dialog.augment.findData(extra.augment_id))
            dialog.add_augment_button.click()
            dialog.save_button.click()
            if dialog.isVisible():
                dialog.reject()

    QTimer.singleShot(0, edit)
    QTest.mouseClick(view.table.viewport(), Qt.LeftButton, pos=view.table.visualItemRect(view.table.item(0, 0)).center())
    app.processEvents()
    assert "等闪现再开团" in view.table.item(0, 0).text()
    assert extra.name in view.table.item(0, 0).text()
    assert c.store.get_match(record.match_id).player.augment_ids[-1] == extra.augment_id
    view.result_filter.setCurrentIndex(2)
    assert view.table.rowCount() == 0
    view.result_filter.setCurrentIndex(0)

    def remove():
        dialog = app.activeModalWidget()
        if isinstance(dialog, QMessageBox):
            next(b for b in dialog.buttons() if b.text() == "确认删除").click()

    view._edit()
    dialog = app.activeModalWidget()
    assert isinstance(dialog, MatchDialog)
    QTimer.singleShot(0, remove)
    click(dialog.delete_button)
    assert view.kpis["games"].text() == "0" and view.kpis["recent_win_rate"].text() == "0.00%"
    assert view.table.rowCount() == view.augment_table.rowCount() == view.hero_table.rowCount() == 0
    assert not c.store.get_match(record.match_id)


def test_poll_pause_stale_result_and_resume(app, tmp_path, monkeypatch):
    c = make_controller(tmp_path, offline=True, demo=False)
    started, release = Event(), Event()
    calls = []

    def poll():
        calls.append(current_thread())
        started.set()
        release.wait(4)
        return MatchSnapshot("Lobby")

    monkeypatch.setattr(c.orchestrator, "poll_once", poll)
    w = MainWindow(c, register_hotkeys=False)
    w.show()
    w.overlay.show()
    try:
        wait_for(started.is_set)
        assert "等待 LOL 客户端" in visible_text(w.overlay)
        click(settings_tab(w, 3).demo_button)
        release.set()
        wait_for(lambda: not c._poll_busy)
        assert c.demo and c.phase == "ChampSelect" and not c._poll_timer.isActive()
        assert len(calls) == 1
        click(w.settings_view.demo_button)
        wait_for(lambda: c.phase == "Lobby", timeout=1)
        assert c._poll_timer.isActive() and 1500 <= c._poll_timer.interval() <= 2000
        assert len(calls) == 2 and all(t != main_thread() for t in calls)
    finally:
        release.set()
        w.quit_application()
    assert all(not t.is_alive() for t in calls)


def test_background_sync_progress_and_icon_delivery(app, tmp_path, monkeypatch):
    c = make_controller(tmp_path, demo=True)
    calls, progress, ready = [], [], []
    release = Event()

    def sync(callback):
        calls.append(current_thread())
        callback(1, 25, "已读取清单")
        release.wait(3)
        raise ValueError("保留已有版本")

    def icon(hero):
        calls.append(current_thread())
        path = tmp_path / "肖像.png"
        Image.new("RGB", (32, 32), "cyan").save(path)
        return path

    monkeypatch.setattr(c.sync_service, "sync", sync)
    monkeypatch.setattr(c.icons, "get_hero_icon", icon)
    c.sync_progress.connect(lambda *args: progress.append(args))
    c.icon_ready.connect(lambda *args: ready.append(args))
    bundle = c.repo.bundle
    try:
        c.sync_data()
        c.request_icon("hero", c.hero_id)
        wait_for(lambda: progress and ready)
        assert c.sync_busy and progress == [(1, 25, "已读取清单")]
        assert ready == [("hero", c.hero_id, str(tmp_path / "肖像.png"))]
        assert c.request_icon("hero", c.hero_id) == ready[0][2]
        assert len(calls) == 2 and all(t != main_thread() for t in calls)
        release.set()
        wait_for(lambda: not c.sync_busy)
        assert c.repo.bundle is bundle
    finally:
        release.set()
        c.shutdown()


def test_screenshot_restores_overlay_and_discards_late_ocr(desktop, monkeypatch):
    c, overlay = desktop.controller, desktop.overlay
    started, release = Event(), Event()
    captures = []

    def capture():
        captures.append(current_thread())
        return Image.new("L", (400, 225))

    def delayed(image):
        started.set()
        release.wait(3)
        return "尖端发明家"

    monkeypatch.setattr("hextech_aram.ui.tasks.capture_screen", capture)
    monkeypatch.setattr(c.ocr, "recognize_image", delayed)
    monkeypatch.setattr(c.ocr, "recognize_lines", lambda _: [])
    try:
        click(overlay.ocr_button)
        assert not overlay.isVisible()
        wait_for(lambda: started.is_set() and overlay.isVisible())
        assert len(captures) == 1 and captures[0] != main_thread()
        c.set_candidates([c.matcher.match("珠光护手").augment_id])
    finally:
        release.set()
    wait_for(lambda: not c.ocr_busy)
    assert len(c.candidate_ids) == 1 and c.repo.get_augment(c.candidate_ids[0]).name == "珠光护手"


def test_live_picks_reconcile_and_record(app, tmp_path, monkeypatch):
    c = make_controller(tmp_path, offline=True, demo=False)
    flow = c.orchestrator
    live = LiveMatchState(LivePlayerState(22, augment_ids=(1002,)))
    monkeypatch.setattr(flow.lcu, "get_gameflow_phase", lambda: "InProgress")
    monkeypatch.setattr(flow.live, "poll_once", lambda: live)
    w = MainWindow(c, register_hotkeys=False)
    w.show()
    try:
        wait_for(lambda: c.phase == "InProgress")
        assert c.picked_ids == (1002,)
        c.remove_pick(1002)
        aid = c.matcher.match("珠光护手").augment_id
        c.set_candidates([aid])
        c.confirm_pick(aid)
        c._poll()
        wait_for(lambda: not c._poll_busy)
        assert c.live_match.player.augment_ids == (aid,) == c.picked_ids
        assert c.build_advice == c.recommender.recommend_live_build(c.live_match)
        monkeypatch.setattr(flow.lcu, "get_gameflow_phase", lambda: "EndOfGame")
        monkeypatch.setattr(flow.lcu, "get_eog_stats", lambda: {
            "gameId": 123, "won": True, "championId": 22, "augmentIds": [1002]})
        c._poll()
        wait_for(lambda: c.last_record is not None)
        assert c.store.get_match("123").player.augment_ids == (aid,)
        assert w.history_view.kpis["games"].text() == "1"
        assert "珠光护手" in w.history_view.table.item(0, 0).text()
    finally:
        w.quit_application()


def test_damaged_database_main_window_still_works(app, tmp_path):
    path = tmp_path / "test.db"
    original = b"corrupt sqlite file" * 400
    path.write_bytes(original)
    c = make_controller(tmp_path, offline=True, demo=True)
    w = MainWindow(c, register_hotkeys=False)
    try:
        w.show()
        app.processEvents()
        assert w.isVisible() and c.store is None and not w.history_view.isEnabled()
        assert w.store_warning.isVisible()
        assert all(text in w.store_warning.text() for text in ("已停用", "备份", "恢复", str(path)))
        w.store_warning.accept()
        c.demo_draw()
        assert len(c.recommendations) == 3
        c.save_demo_record()
        assert "原库已保留" in w.message.toolTip()
    finally:
        w.quit_application()
    assert path.read_bytes() == original


def test_small_screen_and_settings_disclosure(desktop):
    w = desktop
    area = QRect(1280, 0, 720, 480)
    w._resize_for_area(area)
    QApplication.processEvents()
    assert w.minimumSize().shrunkBy(w.contentsMargins()) == QSize(356, 480)
    assert area.contains(w.frameGeometry().marginsRemoved(w.contentsMargins()))
    assert w.match_view.currentWidget().horizontalScrollBar().maximum() == 0
    settings_tab(w, 3)
    text = visible_text(w.settings_view)
    assert all(term in text for term in ("非官方", "Riot Games", "个人学习", "非商用", "相关性", "因果"))
    assert any(ARAMHEX_LICENSE_URL in link.text() and link.openExternalLinks()
               for link in w.settings_view.findChildren(QLabel))


def test_empty_ocr_and_context_changes_clear_old_recommendations(desktop, monkeypatch):
    c = desktop.controller
    c.demo_draw()
    assert c.recommendations
    monkeypatch.setattr("hextech_aram.ui.app_controller.recognize_cards",
                        lambda *args: c.matcher.match_card_texts(["", "", ""]))
    c.request_ocr("unused.png")
    wait_for(lambda: not c.ocr_busy)
    assert not c.candidate_ids and not c.recommendations and c.card_slots == (None,) * 3
    assert not desktop.overlay.confirm_buttons and all(not f.text() for f in desktop.match_view.picker_view.inputs)
    c.set_candidates([1002])
    c.set_hero(22 if c.hero_id != 22 else 1)
    assert not c.candidate_ids and not c.recommendations
    for game_id in ("1", "2"):
        c._apply_snapshot(MatchSnapshot("InProgress", live_match=LiveMatchState(
            LivePlayerState(c.hero_id), game_id=game_id)))
        assert not c.candidate_ids
        c.set_candidates([1002])
    c._apply_snapshot(MatchSnapshot("EndOfGame"))
    assert not c.candidate_ids


def test_classic_shows_recording_disabled_in_real_mode(app, tmp_path, monkeypatch):
    c = make_controller(tmp_path, offline=True, demo=False)
    monkeypatch.setattr(c.orchestrator.lcu, "get_gameflow_phase", lambda: "EndOfGame")
    monkeypatch.setattr(c.orchestrator.lcu, "get_eog_stats", lambda: {
        "gameId": 345, "won": True, "championId": 22, "gameMode": "CLASSIC"})
    w = MainWindow(c, register_hotkeys=False)
    try:
        w.show()
        w.overlay.show()
        wait_for(lambda: c.phase == "EndOfGame")
        assert "CLASSIC" in w.connection.toolTip() and "不自动记录" in visible_text(w.overlay)
        assert "不自动记录" in w.match_view.live_view.hint.text()
        assert not c.store.list_matches()
    finally:
        w.quit_application()


def test_icon_disk_hit_and_short_retry_cooldown(app, tmp_path, monkeypatch):
    c = make_controller(tmp_path, demo=True)
    now = [1.]
    calls = []
    hero = c.repo.get_hero(c.hero_id)
    monkeypatch.setattr("hextech_aram.ui.app_controller.monotonic", lambda: now[0])
    path = c.icons._target("heroes", hero.hero_id, hero.icon_url)
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (8, 8)).save(path)
    monkeypatch.setattr(c.icons, "get_hero_icon", lambda info: calls.append(info))
    try:
        assert c.request_icon("hero", hero.hero_id) == str(path)
        assert not c._icon_pending and not calls
        path.write_bytes(b"corrupt")
        assert c.request_icon("hero", hero.hero_id) is None
        wait_for(lambda: not c._icon_pending)
        assert calls == [hero]
        calls.clear()
        other = next(h for h in c.repo.list_heroes() if h != hero)
        c.request_icon("hero", other.hero_id)
        wait_for(lambda: not c._icon_pending)
        assert calls == [other] and ("hero", other.hero_id) not in c._icon_paths
        now[0] += 10
        c.request_icon("hero", other.hero_id)
        assert not c._icon_pending
        now[0] += 21
        c.request_icon("hero", other.hero_id)
        wait_for(lambda: not c._icon_pending)
        assert calls == [other, other]
    finally:
        c.shutdown()


def test_manual_correction_during_settlement_reaches_stored_record(app, tmp_path, monkeypatch):
    c = make_controller(tmp_path, offline=True, demo=False)
    flow = c.orchestrator
    started, release = Event(), Event()
    phase = ["InProgress"]
    monkeypatch.setattr(flow.lcu, "get_gameflow_phase", lambda: phase[0])
    monkeypatch.setattr(flow.live, "poll_once", lambda: LiveMatchState(
        LivePlayerState(22, augment_ids=(1002,)), game_mode="KIWI", game_id="777"))

    def eog():
        started.set()
        release.wait(4)
        return {"gameId": 777, "won": True, "championId": 22, "augmentIds": [1002]}

    monkeypatch.setattr(flow.lcu, "get_eog_stats", eog)
    w = MainWindow(c, register_hotkeys=False)
    try:
        wait_for(lambda: c.picked_ids == (1002,))
        c._poll_timer.stop()
        phase[0] = "EndOfGame"
        c._poll()
        wait_for(started.is_set)
        c.remove_pick(1002)
        aid = c.matcher.match("珠光护手").augment_id
        c.set_candidates([aid])
        c.confirm_pick(aid)
        release.set()
        wait_for(lambda: c.last_record and c.last_record.player.augment_ids == (aid,))
        assert c.store.get_match("777") == c.last_record and c.picked_ids == (aid,)
        assert "珠光护手" in w.history_view.table.item(0, 0).text()
        c.clear_picks()
        wait_for(lambda: not c.last_record.player.augment_ids)
        assert c.store.get_match("777") == c.last_record
    finally:
        release.set()
        w.quit_application()


def test_shutdown_has_one_deadline_and_stops_ocr_first(app):
    tasks = BackgroundTasks(None)
    release, closed = Event(), Event()
    started = [Event(), Event()]
    delivered = []
    for i, group in enumerate(("icons", "data")):
        tasks.submit(group, lambda idx=i: (started[idx].set(), release.wait(4)),
                     lambda *args: delivered.append(args))
    try:
        assert all(event.wait(2) for event in started)
        begin = monotonic()
        tasks.stop(closed.set, timeout=.12)
        assert closed.is_set() and monotonic() - begin < .6
        assert all(thread.daemon for thread, queue in tasks.workers)
    finally:
        release.set()
        for thread, queue in tasks.workers:
            thread.join(timeout=1)
        app.processEvents()
    assert not delivered


def test_shutdown_finishes_queued_correction_and_cancels_poll(app):
    tasks = BackgroundTasks(None)
    started, closing = Event(), Event()
    calls = []
    tasks.submit("poll", lambda: (started.set(), closing.wait(2)), None)
    tasks.submit("poll", lambda: calls.append("poll"), None)
    tasks.submit("poll", lambda: calls.append("correction"), None, finish_on_stop=True)
    assert started.wait(2)
    tasks.stop(closing.set)
    assert calls == ["correction"]


def test_offline_ui_import_publishes_bundle_and_dictionary_together(app, tmp_path):
    repo = DataRepository(cache_dir=tmp_path / "cache", offline=True)
    c = make_controller(tmp_path, repo=repo, demo=True)
    path = tmp_path / "统计.json"
    files = {name: (FALLBACK_DIR / name).read_bytes().decode() for name in ALL_FILES}
    names = json.loads(files["augments.json"])
    digest = lambda name: sha256(files[name].encode()).hexdigest()
    notices = []
    c.notice.connect(notices.append)
    try:
        for name in ("新词典", None):
            before = repo.snapshot
            names["1002"]["name"] = name
            files["augments.json"] = json.dumps(names)
            manifest = {"patch": "16.24", "mode": "normal", "path": "patches/16.24/normal",
                        "files": {n: {"sha256": digest(n)} for n in ARAMHEX_FILES},
                        "static_sha256": {n: digest(n) for n in STATIC_FILES}}
            path.write_text(json.dumps({"format": PACKAGE_FORMAT, "files": files, "manifest": manifest}),
                            encoding="utf-8")
            c.import_bundle(path)
            wait_for(lambda: not c.sync_busy)
            if name:
                assert repo.snapshot is not before and not repo.using_fallback
            else:
                assert repo.snapshot is before and "导入失败" in notices[-1]
            assert c.matcher.match("新词典").augment == repo.get_augment(1002)
            assert repo.get_augment(1002).name == "新词典"
    finally:
        c.shutdown()
