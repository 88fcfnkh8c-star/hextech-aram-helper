"""阻塞操作只在工作线程中运行。Qt 只向控制器所在的线程交付结果。"""

from itertools import product
from pathlib import Path
from queue import SimpleQueue
from threading import Event, Thread
from time import monotonic

from PIL import Image
from PySide6.QtCore import QCoreApplication, QEventLoop, QObject, QTimer, Qt, Signal, Slot

from ..config import DEFAULT_OCR_REGIONS
from ..monitor import LcuClient, LiveClientMonitor, window_tracker
from ..ocr import capture_screen
from ..ocr.augment_matcher import deduplicate_matches
from ..ocr.game_scanner import card_regions_for, recognize_title_matches
from ..ocr.winrt_ocr import crop_regions


class BackgroundTasks(QObject):
    finished = Signal(object, object, object)

    def __init__(self, parent):
        super().__init__(parent)
        self.stopping = Event()
        # ThreadPoolExecutor 在解释器退出时会无期限 join，慢连接可能留下隐藏进程。
        # 各组保持独立队列。战绩更正独立同步提交，不进入慢速轮询队列。
        self.queues = {}
        self.workers = []
        for group, count in (("poll", 1), ("ocr", 1), ("data", 1), ("update", 1),
                             ("diagnostics", 3), ("icons", 6)):
            queue = self.queues[group] = SimpleQueue()
            for i in range(count):
                thread = Thread(target=self._worker, args=(queue,), daemon=True,
                                name=f"hex-{group}-{i}")
                self.workers.append((thread, queue))
                thread.start()
        self.finished.connect(self._deliver, Qt.QueuedConnection)

    def submit(self, group, work, done, *, finish_on_stop=False):
        if not self.stopping.is_set():
            self.queues[group].put((work, done, finish_on_stop))

    def _worker(self, queue):
        while (task := queue.get()) is not None:
            # 取消尚未开始的轮询和下载。
            if not self.stopping.is_set() or task[2]:
                self._run(task[0], task[1])
            del task

    def _run(self, work, done):
        result = error = None
        try:
            result = work()
        except Exception as exc:
            error = exc
        if not self.stopping.is_set():
            self.finished.emit(done, result, error)

    @Slot(object, object, object)
    def _deliver(self, done, result, error):
        if not self.stopping.is_set():
            done(result, error)

    def stop(self, close_ocr, timeout=2.5):
        if self.stopping.is_set():
            return
        deadline = monotonic() + timeout
        self.stopping.set()
        closer = Thread(target=close_ocr, name="hex-close-ocr", daemon=True)
        closer.start()
        # 只给图标线程很短的时间清理临时文件。若仍在等待首字节，
        # 守护线程会在收到数据时自行取消，不必等满网络超时。
        icon_deadline = min(deadline, monotonic() + .05)
        threads = [(closer, deadline)]
        for thread, queue in self.workers:
            queue.put(None)
            threads.append((thread, icon_deadline if queue is self.queues["icons"] else deadline))
        if QCoreApplication.instance() is None:
            for thread, end in threads:
                thread.join(timeout=max(0, end - monotonic()))
            return

        def waiting():
            now = monotonic()
            return any(now < end and t.is_alive() for t, end in threads)

        # 所有任务共用一个总时限。等待期间继续响应重绘，超时不再阻塞退出。
        loop = QEventLoop()
        timer = QTimer()
        timer.timeout.connect(lambda: None if waiting() else loop.quit())
        timer.start(15)
        if waiting():
            loop.exec(QEventLoop.ExcludeUserInputEvents)
        timer.stop()


def _diagnose_lcu():
    lcu = LcuClient(timeout=.4)
    with lcu.session:
        info = lcu.diagnose()
    paths = info["lockfiles"]
    if info["connected"]:
        status = True
        detail = " · ".join(filter(None, ("已连接", info["summoner_name"], info["phase"])))
    else:
        status = False if paths else None
        detail = info["error"] or "暂未连接"
    empty = set(info.get("empty_lockfiles", ()))
    candidates = [path + ("（空文件）" if path in empty else "") for path in paths]
    source = info.get("auth_source") or "无"
    return status, "\n".join([detail, f"当前认证来源：{source}", "发现的候选文件：", *(candidates or ["无"])])


def _diagnose_ocr(ocr):
    try:
        # 走完整的中文引擎初始化与识别通路，无需截取桌面。
        with Image.new("L", (96, 32), 255) as sample:
            ocr.recognize_image(sample)
    except (OSError, ValueError, RuntimeError, AttributeError) as exc:
        return False, f"不可用 · {exc}"
    return True, "已就绪"


def diagnostic_checks(repo, ocr):
    """每项独立投递，两个窗口优先，LCU、Live Client 和中文引擎并行检测。"""
    def client():
        return (True, "已检测到") if window_tracker.find_lol_client_window() else (None, "未发现可见窗口")

    def game():
        window = window_tracker.find_lol_game_window()
        if window:
            rect = window[1]
            return True, f"已检测到 · {rect.width} × {rect.height}"
        return None, "未发现可见窗口"

    def live():
        monitor = LiveClientMonitor(repo, timeout=.4)
        with monitor.session:
            return (True, "已连接") if monitor.is_connected() else (None, "等待进入对局")

    return {"client": client, "game": game, "lcu": _diagnose_lcu, "ocr": lambda: _diagnose_ocr(ocr),
            "live": live}


def recognize_cards(engine, matcher, regions, path: Path | None, stop, captured, game_hwnd=None):
    """优先按三卡比例识别。也支持导入只含三行标题或紧密并排的测试图。"""
    if path is None:
        try:
            if stop.is_set():
                return None
            if game_hwnd is None:
                frame = capture_screen()  # F8 使用独立的主屏整卡校准。
            else:
                # 隐藏助手及等待工作队列期间，游戏可能已经移屏、失焦或重启。
                window = window_tracker.find_lol_game_window()
                if not window_tracker.is_game_foreground(window) or window[0] != game_hwnd:
                    return None
                try:
                    frame = capture_screen(window[1])
                except Exception:
                    if window_tracker.find_lol_game_window() != window:
                        return None
                    raise
        finally:
            captured()
    else:
        frame = Image.open(path)

    def recognize(image):
        if stop.is_set():
            raise InterruptedError()
        image.thumbnail((3800, 3800))
        return engine.recognize_image(image)

    def rank(row):
        return sum(not m.low_confidence for m in row), sum(m.score for m in row)

    with frame:
        cards = crop_regions(frame, card_regions_for(*frame.size, regions))
        matches = matcher.match_card_texts([recognize(card) for card in cards])
        if (tuple(regions) == DEFAULT_OCR_REGIONS and callable(getattr(engine, "recognize_lines", None))
                and any(m.low_confidence for m in matches)):
            if stop.is_set():
                raise InterruptedError()
            titles = recognize_title_matches(frame, engine, matcher)
            # 三个槽位各有两种来源。去重后优先保留最多的可靠名称，再比较总分。
            choices = (deduplicate_matches(list(row)) for row in product(*zip(matches, titles, strict=True)))
            matches = max(choices, key=rank)
        if path is not None and any(m.low_confidence for m in matches):
            lines = recognize(frame).splitlines()
            candidates = [matcher.match_card_texts(lines[:3])]
            if len(lines) < 3:
                thirds = crop_regions(frame, [(i / 3, 0, 1 / 3, 1) for i in range(3)])
                candidates.append(matcher.match_card_texts([recognize(card) for card in thirds]))
            matches = max([matches, *candidates], key=rank)
    return matches
