"""阻塞操作只在工作线程中运行。Qt 只向控制器所在的线程交付结果。"""

from pathlib import Path
from queue import SimpleQueue
from threading import Event, Thread
from time import monotonic

from PIL import Image
from PySide6.QtCore import QCoreApplication, QEventLoop, QObject, QTimer, Qt, Signal, Slot

from ..ocr import capture_screen_regions
from ..ocr.winrt_ocr import crop_regions


class BackgroundTasks(QObject):
    finished = Signal(object, object, object)

    def __init__(self, parent):
        super().__init__(parent)
        self.stopping = Event()
        # ThreadPoolExecutor 在解释器退出时会无期限 join，慢连接可能留下隐藏进程。
        # 各组保持独立队列，尤其是轮询和手工更正必须按提交顺序串行执行。
        self.queues = {}
        self.workers = []
        for group, count in (("poll", 1), ("ocr", 1), ("data", 1), ("update", 1), ("icons", 4)):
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
            # 取消尚未开始的轮询和下载，已提交的手工更正仍按顺序落库。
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
        threads = [closer]
        for thread, queue in self.workers:
            queue.put(None)
            threads.append(thread)
        if QCoreApplication.instance() is None:
            for thread in threads:
                thread.join(timeout=max(0, deadline - monotonic()))
            return

        def waiting():
            return monotonic() < deadline and any(t.is_alive() for t in threads)

        # 所有任务共用一个截止时间。等待期间继续响应重绘，超时不再阻塞退出。
        loop = QEventLoop()
        timer = QTimer()
        timer.timeout.connect(lambda: None if waiting() else loop.quit())
        timer.start(15)
        if waiting():
            loop.exec(QEventLoop.ExcludeUserInputEvents)
        timer.stop()


def recognize_cards(engine, matcher, regions, path: Path | None, stop, captured):
    """优先按三卡比例识别。也支持导入只含三行标题或紧密并排的测试图。"""
    if path is None:
        try:
            cards = capture_screen_regions(regions)
        finally:
            captured()
    else:
        with Image.open(path) as image:
            cards = crop_regions(image, regions)

    def recognize(image):
        if stop.is_set():
            raise InterruptedError()
        image.thumbnail((3800, 3800))
        return engine.recognize_image(image)

    matches = matcher.match_card_texts([recognize(card) for card in cards])
    if path is not None and any(m.low_confidence for m in matches):
        with Image.open(path) as image:
            lines = recognize(image).splitlines()
            candidates = [matcher.match_card_texts(lines[:3])]
            if len(lines) < 3:
                thirds = crop_regions(image, [(i / 3, 0, 1 / 3, 1) for i in range(3)])
                candidates.append(matcher.match_card_texts([recognize(card) for card in thirds]))
        matches = max([matches, *candidates], key=lambda group: sum(m.score for m in group))
    return matches
