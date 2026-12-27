"""图标预热只接触独立缓存和内存响应，不访问外网。"""

import os
from dataclasses import replace
from io import BytesIO
from threading import Event, current_thread, main_thread
from time import monotonic

import pytest
import requests
from PIL import Image

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from hextech_aram.data.repository import DataRepository
from hextech_aram.ui.app_controller import AppController


@pytest.fixture
def controller(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    c = AppController(DataRepository(tmp_path / "cache"), demo=True, icon_dir=tmp_path / "icons",
                      settings_path=tmp_path / "settings.json", db_path=tmp_path / "test.db")
    monkeypatch.setattr(c, "_reload_hotkeys", lambda *args: "")
    try:
        yield c
    finally:
        c.shutdown()
        app.processEvents()


def _wait_until(ready):
    deadline = monotonic() + 3
    while not ready():
        assert monotonic() < deadline
        QTest.qWait(5)


@pytest.mark.parametrize("offline, register_hotkeys", [(False, False), (True, True)])
def test_no_icon_warmup_on_quick_close_or_offline(controller, offline, register_hotkeys):
    c = controller
    c.offline = offline
    c.start(register_hotkeys=register_hotkeys)
    assert not c._icon_warmup_timer.isActive()


def test_warmup_uses_current_top_16_and_skips_cached_sizes(controller, monkeypatch):
    c = controller
    assert sum(queue is c.tasks.queues["icons"] for _, queue in c.tasks.workers) == 6
    calls, notices = [], []
    c.notice.connect(notices.append)
    png = BytesIO()
    Image.new("RGBA", (8, 8), "blue").save(png, format="PNG")

    def get(session, url, **kwargs):
        calls.append((url, kwargs["timeout"], current_thread()))
        response = requests.Response()
        response.status_code = 200
        response.raw = BytesIO(png.getvalue())
        return response

    monkeypatch.setattr(requests.Session, "get", get)
    c.start()
    timer = c._icon_warmup_timer
    assert timer.isActive() and timer.interval() == 4000 and not calls
    c.set_band("high")
    top = [c.repo.get_augment(a.augment_id) for a in c.recommender.list_global_augments()[:16]]
    # 第一枚只缓存大图，第二枚只缓存小图。
    first = top[0]
    c.repo.bundle.augments[first.augment_id] = replace(first, small_icon_url=first.large_icon_url + "?small")
    for info, url in ((first, first.large_icon_url), (top[1], top[1].small_icon_url)):
        path = c.icons._target("augments", info.augment_id, url)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(png.getvalue())

    for _ in range(17):
        if not timer.isActive():
            break
        timer.stop()
        timer.timeout.emit()
        _wait_until(lambda: not c._icon_pending)
    assert not timer.isActive() and not notices
    assert [url for url, _, _ in calls] == [a.small_icon_url or a.large_icon_url for a in top[2:]]
    assert all(timeout == 10 and thread is not main_thread() for _, timeout, thread in calls)
    assert len(list((c.icons.cache_dir / "augments").glob("*.png"))) == 16
    assert all(c.cached_icon("augment", a.augment_id) for a in top)


def test_warmup_yields_to_interaction_and_slow_response_does_not_delay_exit(controller, monkeypatch):
    c = controller
    first, second, *_ = c.recommender.list_global_augments()
    entered, release = Event(), Event()
    calls = []

    def download(info, large=False):
        calls.append(info.augment_id)
        if info.augment_id == first.augment_id:
            entered.set()
            release.wait(4)

    monkeypatch.setattr(c.icons, "get_augment_icon", download)
    c.start()
    try:
        c._icon_warmup_timer.timeout.emit()
        assert entered.wait(2)
        c.request_icon("augment", first.augment_id)
        c.request_icon("augment", second.augment_id)
        _wait_until(lambda: ("augment", second.augment_id) not in c._icon_pending)
        c._icon_warmup_timer.timeout.emit()
        assert calls == [first.augment_id, second.augment_id]
        begin = monotonic()
        c.shutdown()
        assert monotonic() - begin < 1
        assert c.tasks.stopping.is_set() and not c._icon_warmup_timer.isActive()
    finally:
        release.set()
        c.shutdown()
        for thread, queue in c.tasks.workers:
            if queue is c.tasks.queues["icons"]:
                thread.join(timeout=1)
    assert calls == [first.augment_id, second.augment_id]
