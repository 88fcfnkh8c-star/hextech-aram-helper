"""前台游戏三卡检测器。每个对局在同一 OCR 工作线程上顺序调用。"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from PIL import Image

from ..config import DEFAULT_CARD_TITLE_REGIONS, OcrRegion
from ..models import DetectedHudCard
from .augment_matcher import AugmentMatcher
from .winrt_ocr import WinRtOcrEngine, capture_screen, region_boxes

if TYPE_CHECKING:
    from ..monitor.window_tracker import WindowRect


@dataclass(frozen=True, slots=True)
class HudScanResult:
    active: bool
    cards: tuple[DetectedHudCard, ...] = ()
    cleared: bool = False  # 仅从显示转为隐藏的那一帧发出
    reused: bool = False


def _crop_titles(source: "Image.Image | WindowRect", regions: Sequence[OcrRegion]) -> list[Image.Image]:
    if isinstance(source, Image.Image):
        return [source.crop(box) for box in region_boxes(source.size, regions)]

    from ..monitor.window_tracker import WindowRect

    boxes = region_boxes((source.width, source.height), regions)
    # 一次抓取覆盖三条标题的最小矩形，避免整屏拷贝和分三次截图的时间差。
    xs, ys, rights, bottoms = zip(*boxes)
    x, y = min(xs), min(ys)
    strip = WindowRect(source.left + x, source.top + y, max(rights) - x, max(bottoms) - y)
    with capture_screen(strip) as frame:
        return [frame.crop((l - x, t - y, r - x, b - y)) for l, t, r, b in boxes]


class GameAugmentScanner:
    def __init__(self, ocr_engine: WinRtOcrEngine, matcher: AugmentMatcher,
                 regions: Sequence[OcrRegion] = DEFAULT_CARD_TITLE_REGIONS):
        self.ocr_engine = ocr_engine
        self.matcher = matcher
        self.regions = tuple(regions)
        self.reset()

    def reset(self) -> None:
        self._signatures: tuple[bytes, ...] = ()
        self._cards: tuple[DetectedHudCard, ...] = ()
        self._misses = 0

    @property
    def active(self) -> bool:
        return bool(self._cards)

    def _miss(self, signatures: tuple[bytes, ...]) -> HudScanResult:
        # 第一次失配保留上次命中的指纹，避免静止的黑屏复用到旧卡。
        if self.active and not self._misses:
            self._misses = 1
            return HudScanResult(True, self._cards, reused=True)
        cleared = self.active
        self.reset()
        self._signatures = signatures
        return HudScanResult(False, cleared=cleared)

    def scan_frame(self, image_or_rect: "Image.Image | WindowRect", force: bool = False) -> HudScanResult:
        from .preprocess import compute_frame_signature, is_likely_augment_strip, signature_changed

        titles = _crop_titles(image_or_rect, self.regions)
        signatures = tuple(map(compute_frame_signature, titles))
        changed = [i for i, sig in enumerate(signatures) if force or not self._signatures
                   or signature_changed(self._signatures[i], sig)]
        if not changed:
            self._misses = 0
            return HudScanResult(self.active, self._cards, reused=True)
        if not force and sum(map(is_likely_augment_strip, titles)) < 2:
            return self._miss(signatures)

        # 刷新只识别变化的卡位，保留其他文字再整体去重。空闲帧没有可复用的标题。
        texts = [card.raw_text for card in self._cards] if self.active else [""] * 3
        slots = changed if self.active else range(3)
        images = [titles[i] for i in slots]
        fast = getattr(self.ocr_engine, "recognize_cards_fast", None)
        results = fast(images, self.matcher) if fast else [self.ocr_engine.recognize_image(im) for im in images]
        for index, text in zip(slots, results, strict=True):
            texts[index] = text
        matches = self.matcher.match_card_texts(texts)
        if sum(not m.low_confidence for m in matches) < 2:
            return self._miss(signatures)

        self._misses = 0
        self._signatures = signatures
        self._cards = tuple(
            DetectedHudCard(i, match.augment_id, texts[i], match.score, self.regions[i])
            for i, match in enumerate(matches)
        )
        return HudScanResult(True, self._cards)
