"""阻塞操作只在工作线程中运行。Qt 只向控制器所在的线程交付结果。"""

from itertools import product
from pathlib import Path
from queue import SimpleQueue
from threading import Event, Thread
from time import monotonic

from PIL import Image, ImageOps
from PySide6.QtCore import QCoreApplication, QEventLoop, QObject, QTimer, Qt, Signal, Slot

from ..config import DEFAULT_FOUR_CARD_OCR_REGIONS, DEFAULT_FOUR_CARD_TITLE_REGIONS, DEFAULT_OCR_REGIONS
from ..monitor import LcuClient, LiveClientMonitor, window_tracker
from ..ocr import capture_screen
from ..ocr.augment_matcher import deduplicate_matches, is_partial_title
from ..ocr.game_scanner import card_regions_for, recognize_title_reading, title_regions_for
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


class _CardMatches(list):
    """保留原有的列表接口，只将各槽位的文字随本次任务交回，不持有截图。"""

    def __init__(self, matches, texts, titles, alternatives):
        super().__init__(matches)
        self.texts = texts
        self.titles = titles
        self.alternatives = alternatives


def _best_read(rows, *, titles=None):
    # 命中数相同就保留定位出的四卡空位，避免三行纯文本将后续卡片向前挪。
    keep_four = titles is not None and len(titles) == 4

    # 完整卡名与其断行片段同时出现时，不能让片段的 1.0 压过整卡中的 0.99。
    def rank(row):
        confident = sum(m.recognized and not m.low_confidence for m in row)
        partial = sum(any(is_partial_title(m, other[i]) for other in rows if len(other) == len(row))
                      for i, m in enumerate(row))
        return confident, keep_four and len(row) == 4, -partial, sum(m.score for m in row)

    return max(rows, key=rank)


def _combine_titles(matches, titles):
    # 两种布局的列不能按下标混用。
    if len(matches) != len(titles):
        return _best_read([titles, matches], titles=titles)
    # 整卡说明可能提及其他海克斯。可靠标题优先，仍允许整卡补全断行片段。
    choices = []
    for card, title in zip(matches, titles, strict=True):
        if title.exact_title and not is_partial_title(title, card):
            choices.append((title,))
        else:
            choices.append((card, title))
    return _best_read([deduplicate_matches(list(row)) for row in product(*choices)])


def rematch_cards(result, matcher):
    if not isinstance(result, _CardMatches):
        return matcher.match_card_texts([m.name for m in result])
    matches = matcher.match_card_texts(result.texts)
    titles = None
    if result.titles is not None:
        _, titles = result.titles.match(matcher)
        matches = _combine_titles(matches, titles)
    return _best_read([matches, *(_match_alternative(matcher, *row) for row in result.alternatives)],
                      titles=titles)


def _match_alternative(matcher, texts, titles_only, four_card_reading=None):
    if titles_only:
        return deduplicate_matches([matcher.match_title(text) for text in texts])
    cards = matcher.match_card_texts(texts)
    if four_card_reading is None:
        return cards
    regions = title_regions_for(*four_card_reading.size, DEFAULT_FOUR_CARD_TITLE_REGIONS)
    return _combine_titles(cards, four_card_reading.match_for_regions(matcher, regions))


def _import_alternatives(frame, recognize, *, adaptive):
    """只有导入图片才尝试纯标题列表或无间距并排的整卡，保留原文供换词典后重匹配。"""
    # 纯标题测试图常裁得很紧。给 WinRT 留出字边，避免把靠边的「快」读成「决」。
    margin = 24
    frame.thumbnail((3800 - 2 * margin,) * 2)
    with ImageOps.expand(frame, border=margin, fill=frame.getpixel((0, 0))) as padded:
        lines = recognize(padded).splitlines()
    counts = (3, 4) if adaptive else (3,)
    if len(lines) in counts:
        yield lines, True
    for n in counts:
        columns = [(i / n, 0, 1 / n, 1) for i in range(n)]
        yield [recognize(card) for card in crop_regions(frame, columns)], False


def recognize_cards(engine, matcher, regions, path: Path | None, stop, captured, game_hwnd=None,
                    manual_window=None):
    """默认先在同一帧定位标题，再按对应卡位补读。三框手动校准始终优先。"""
    if path is None:
        try:
            if stop.is_set():
                return None
            if game_hwnd is None:
                # 手动点击助手后隐藏窗口会改变焦点。保留点击时选中的游戏，使用其最新客户区。
                window = window_tracker.find_lol_game_window() if manual_window else None
                if window_tracker.is_usable_game_window(window) and window[0] == manual_window[0]:
                    frame = capture_screen(window[1])
                else:
                    frame = capture_screen()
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

    title_reading, alternatives = None, []
    with frame:
        adaptive = tuple(regions) == DEFAULT_OCR_REGIONS
        compare_four = adaptive and path is None
        full = card_regions_for(*frame.size, regions)
        titles = None
        if adaptive and callable(getattr(engine, "recognize_lines", None)):
            if stop.is_set():
                raise InterruptedError()
            title_reading, titles = recognize_title_reading(frame, engine, matcher)
            compare_four = len(titles) == 3 and not title_reading.localized
            if len(titles) == 4:
                # 精裁可能只读到说明里的卡名子串，仍需用整卡核对。
                if all(m.exact_title and not matcher.may_wrap(m) for m in titles):
                    return _CardMatches(titles, [""] * len(titles), title_reading, alternatives)
                # 标题横坐标已经包含紧凑间距和超宽屏偏移，只取整卡的纵向范围。
                _, y, _, h = DEFAULT_FOUR_CARD_OCR_REGIONS[0]
                full = tuple((x, y, w, h) for x, _, w, _ in title_reading.regions)
        texts = [recognize(card) for card in crop_regions(frame, full)]
        cards = matcher.match_card_texts(texts)
        matches = _combine_titles(cards, titles) if titles is not None else cards
        # 孤立的宽带命中不能确定卡距。即使精裁碰巧补齐三张，也要核对整卡漏读。
        if compare_four and any(m.low_confidence for m in cards):
            four = card_regions_for(*frame.size, DEFAULT_FOUR_CARD_OCR_REGIONS)
            row = [recognize(card) for card in crop_regions(frame, four)]
            # 保存同帧的宽带原文，换词典后仍按四卡列重匹配，导入的等分列不使用该定位。
            alternative = (row, False, title_reading)
            alternatives.append(alternative)
            matches = _best_read([matches, _match_alternative(matcher, *alternative)], titles=titles)
        if path is not None and any(m.low_confidence for m in matches):
            for row, titles_only in _import_alternatives(frame, recognize, adaptive=adaptive):
                alternatives.append((row, titles_only))
                matches = _best_read([matches, _match_alternative(matcher, row, titles_only)], titles=titles)
                # 三行标题也可能合并了相邻两列。自动布局须核对四列后才能结束。
                if (titles_only and (not adaptive or len(matches) == 4)
                        and all(not m.low_confidence and m.exact_title for m in matches)):
                    break
    return _CardMatches(matches, texts, title_reading, alternatives)
