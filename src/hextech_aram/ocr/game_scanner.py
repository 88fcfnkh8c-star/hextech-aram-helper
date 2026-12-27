"""前台游戏三卡检测器。每个对局在同一 OCR 工作线程上顺序调用。"""

from collections.abc import Sequence
from dataclasses import dataclass
from time import monotonic
from typing import TYPE_CHECKING

from PIL import Image

from ..config import DEFAULT_CARD_TITLE_REGIONS, DEFAULT_OCR_REGIONS, OcrRegion
from ..models import DetectedHudCard
from .augment_matcher import AugmentMatch, AugmentMatcher, deduplicate_matches, normalize_text
from .winrt_ocr import WinRtOcrEngine, capture_screen, region_boxes

if TYPE_CHECKING:
    from ..monitor.window_tracker import WindowRect

_MISS_TTL = 1.2
_PROBE_INTERVAL = 1.0


@dataclass(frozen=True, slots=True)
class HudScanResult:
    active: bool
    cards: tuple[DetectedHudCard, ...] = ()
    cleared: bool = False  # 仅从显示转为隐藏的那一帧发出
    reused: bool = False


def _content_scale(width: int, height: int) -> float:
    return 16 * height / (9 * width) if height > 0 and width > 1.85 * height else 1.


def _centered(width, height, regions, defaults):
    """超宽屏默认布局居于 16:9 画幅内。手动校准值始终相对整个客户区。"""
    scale = _content_scale(width, height)
    regions = tuple(regions)
    if regions != defaults or scale == 1:
        return regions
    offset = (1 - scale) / 2
    return tuple((offset + x * scale, y, w * scale, h) for x, y, w, h in regions)


def title_regions_for(width: int, height: int, regions: Sequence[OcrRegion]) -> tuple[OcrRegion, ...]:
    return _centered(width, height, regions, DEFAULT_CARD_TITLE_REGIONS)


def card_regions_for(width: int, height: int, regions: Sequence[OcrRegion]) -> tuple[OcrRegion, ...]:
    return _centered(width, height, regions, DEFAULT_OCR_REGIONS)


@dataclass(slots=True)
class _Strip:
    """同一帧的宽带或自定义三框外接矩形。原点、区域和遮挡均相对客户区。"""

    image: Image.Image
    left: int
    top: int
    width: int
    height: int
    regions: tuple[OcrRegion, ...]
    excluded: list[tuple[int, int, int, int]]

    def blocked(self, x, y):
        return any(l <= x < r and t <= y < b for l, t, r, b in self.excluded)

    def crop(self, region: OcrRegion) -> Image.Image:
        x, y, w, h = region
        return self.image.crop((round(x * self.width) - self.left, round(y * self.height) - self.top,
                                round((x + w) * self.width) - self.left, round((y + h) * self.height) - self.top))

    def signatures(self, regions) -> tuple[bytes, ...]:
        from .preprocess import compute_frame_signature

        return tuple(compute_frame_signature(self.crop(region)) for region in regions)


def _capture_strip(source: "Image.Image | WindowRect", regions, wide, exclude_rects=()) -> _Strip:
    width, height = source.width, source.height
    regions = title_regions_for(width, height, regions)
    if wide:
        half = .34 * _content_scale(width, height)
        left, right = round((.5 - half) * width), round((.5 + half) * width)
        top, bottom = round(.31 * height), round(.50 * height)
    else:
        xs, ys, rights, bottoms = zip(*region_boxes((width, height), regions))
        left, top, right, bottom = min(xs), min(ys), max(rights), max(bottoms)
    if isinstance(source, Image.Image):
        dx = dy = 0
        image = source.crop((left, top, right, bottom))
    else:
        from ..monitor.window_tracker import WindowRect

        dx, dy = source.left, source.top
        image = capture_screen(WindowRect(dx + left, dy + top, right - left, bottom - top))

    excluded = []
    for rect in exclude_rects:
        x, y = rect.left - dx, rect.top - dy
        l, t, r, b = max(left, x), max(top, y), min(right, x + rect.width), min(bottom, y + rect.height)
        if l < r and t < b:
            # 屏蔽像素也保护无行坐标的精裁、补识及校准通路。
            image.paste(0, (l - left, t - top, r - left, b - top))
            excluded.append((l, t, r, b))
    return _Strip(image, left, top, width, height, regions, excluded)


@dataclass(frozen=True, slots=True)
class _Hit:
    slot: int
    text: str
    match: AugmentMatch
    x: float
    y: float
    h: float


def _title_row(strip, engine, matcher) -> dict[int, _Hit]:
    """按行聚合，防止把不同高度的说明、角标和标题拼成三选一。"""
    centers = [x + w / 2 for x, _, w, _ in strip.regions]
    candidates = []
    for line in engine.recognize_lines(strip.image):
        x, y = strip.left + line.x + line.w / 2, strip.top + line.y + line.h / 2
        if strip.blocked(x, y):
            continue
        x, y, h = x / strip.width, y / strip.height, line.h / strip.height
        slot = min(range(3), key=lambda i: abs(centers[i] - x))
        if abs(x - centers[slot]) > strip.regions[slot][2] / 2 or not .325 <= y <= .475:
            continue
        if not .010 <= h <= .055:
            continue
        match = matcher.match(line.text)
        if not match.recognized or match.low_confidence or len(normalize_text(line.text)) > len(normalize_text(match.name)) + 1:
            continue
        candidates.append(_Hit(slot, line.text, match, x, y, h))

    best = {}
    best_rank = ()
    candidates.sort(key=lambda hit: (hit.match.score, hit.h), reverse=True)
    for first in candidates:
        row = {}
        names = set()
        for hit in candidates:
            if (0 <= hit.y - first.y <= .8 * min(first.h, hit.h)
                    and hit.slot not in row and hit.match.name not in names):
                row[hit.slot] = hit
                names.add(hit.match.name)
        rank = (len(row), sum(hit.match.score for hit in row.values()),
                sum(hit.h for hit in row.values()), -abs(first.y - .4))
        if rank > best_rank:
            best, best_rank = row, rank
    return best


def _read_crops(engine, matcher, images):
    fast = getattr(engine, "recognize_cards_fast", None)
    if fast:
        return fast(images, matcher)
    from .preprocess import enhance_title

    return [engine.recognize_image(enhance_title(image, binary=True)) for image in images]


def _read_wide(strip, engine, matcher, *, probe=False):
    row = _title_row(strip, engine, matcher)
    regions = list(strip.regions)
    texts = [""] * 3
    if len(row) < 2:
        # 低频哨探若连一个候选也没有，不把普通团战扩大为六次精裁识别。
        if not probe or row:
            texts = _read_crops(engine, matcher, [strip.crop(r) for r in regions])
    elif len(row) == 2:
        # 由另外两张实测中心推断缺卡位置，随整行的横向、纵向平移一起移动。
        dx = sum(hit.x - regions[i][0] - regions[i][2] / 2 for i, hit in row.items()) / len(row)
        cy = sum(hit.y for hit in row.values()) / len(row)
        height = sum(hit.h for hit in row.values()) / len(row)
        for i, (x, _, w, _) in enumerate(regions):
            if i in row:
                continue
            regions[i] = (x + dx, cy - height / 2, w, height)
            if not strip.blocked((x + dx + w / 2) * strip.width, cy * strip.height):
                crop_height = min(.085, height * 2.2)
                crop = strip.crop((x + dx, cy - crop_height / 2, w, crop_height))
                texts[i], = _read_crops(engine, matcher, [crop])

    matches = [matcher.match(text) for text in texts]
    for i, hit in row.items():
        if hit.match.score >= matches[i].score:
            texts[i], matches[i] = hit.text, hit.match
            w = regions[i][2]
            regions[i] = (hit.x - w / 2, hit.y - hit.h / 2, w, hit.h)
    return texts, deduplicate_matches(matches), regions


def recognize_title_matches(image: Image.Image, engine, matcher) -> list[AugmentMatch]:
    """F8 和导入复用自动识别的行定位、补识和去重，单卡也可参与择优。"""
    strip = _capture_strip(image, DEFAULT_CARD_TITLE_REGIONS, True)
    return _read_wide(strip, engine, matcher)[1]


class GameAugmentScanner:
    def __init__(self, ocr_engine: WinRtOcrEngine, matcher: AugmentMatcher,
                 regions: Sequence[OcrRegion] = DEFAULT_CARD_TITLE_REGIONS):
        self.ocr_engine = ocr_engine
        self.matcher = matcher
        self.regions = tuple(regions)
        self._wide = (self.regions == DEFAULT_CARD_TITLE_REGIONS
                      and callable(getattr(ocr_engine, "recognize_lines", None)))
        self.reset()

    def reset(self) -> None:
        self._signatures: tuple[bytes, ...] = ()
        self._cards: tuple[DetectedHudCard, ...] = ()
        self._misses = 0
        self._miss_until = self._probe_at = 0.
        self._retried_crops = False

    @property
    def active(self) -> bool:
        return bool(self._cards)

    def _miss(self, signatures: tuple[bytes, ...]) -> HudScanResult:
        # 第一次失配保留上次命中的指纹，避免静止的黑屏复用到旧卡。
        if self.active and not self._misses:
            self._misses = 1
            return HudScanResult(True, self._cards, reused=True)
        cleared = self.active
        self._cards = ()
        self._misses = 0
        self._signatures = signatures
        return HudScanResult(False, cleared=cleared)

    def scan_frame(self, image_or_rect: "Image.Image | WindowRect", force: bool = False, *,
                   exclude_rects: Sequence["WindowRect"] = ()) -> HudScanResult:
        """排除矩形为虚拟桌面物理像素，传入 PIL 图时相对于图片左上角。"""
        from .preprocess import is_flashing, is_likely_augment_strip, signature_changed

        strip = _capture_strip(image_or_rect, self.regions, self._wide, exclude_rects)
        regions = strip.regions
        # 等待弹窗时覆盖可能偏移的标题，命中后仅检查实际标题行，忽略周围动画。
        if self.active:
            samples = [card.rect_ratio for card in self._cards]
        elif self._wide:
            samples = [(x, .31, w, .19) for x, _, w, _ in regions]
        else:
            samples = regions
        signatures = strip.signatures(samples)
        now = monotonic()
        retry = not self.active and now >= (self._probe_at if self._wide else self._miss_until)
        changed = [i for i, sig in enumerate(signatures) if force or not self._signatures
                   or signature_changed(self._signatures[i], sig)]
        if not changed and not retry:
            self._misses = 0
            return HudScanResult(self.active, self._cards, reused=True)

        titles = [strip.crop(r) for r in regions]
        likely = force or sum(map(is_likely_augment_strip, titles)) >= 2
        if self._wide:
            if changed:
                self._retried_crops = False
            probe = not likely
            if probe:
                textured = sum(max(sig) - min(sig) > 12 for sig in signatures) >= 2
                if is_flashing(self._signatures, signatures) or (self.active and not textured):
                    return self._miss(signatures)
                if now < self._probe_at:
                    if self.active and not self._misses:
                        return HudScanResult(True, self._cards, reused=True)
                    return self._miss(signatures)
                # 预筛与宽带同时漏掉暗字时，静止一轮后允许三框增强一次。
                if textured and not changed and not self._retried_crops:
                    probe = False
                    self._retried_crops = True
            elif not force and not self.active and now < self._miss_until:
                return self._miss(signatures)
            self._probe_at = now + _PROBE_INTERVAL
            texts, matches, regions = _read_wide(strip, self.ocr_engine, self.matcher, probe=probe)
        else:
            if not likely:
                self._miss_until = now + _MISS_TTL
                return self._miss(signatures)
            # 自定义校准和旧引擎只重识别发生变化的卡位。
            texts = [card.raw_text for card in self._cards] if self.active else [""] * 3
            slots = changed if self.active else range(3)
            results = _read_crops(self.ocr_engine, self.matcher, [titles[i] for i in slots])
            for i, text in zip(slots, results, strict=True):
                texts[i] = text
            matches = self.matcher.match_card_texts(texts)

        if sum(m.recognized and not m.low_confidence for m in matches) < 2:
            if likely:
                self._miss_until = now + _MISS_TTL
            return self._miss(signatures)

        self._misses = 0
        self._miss_until = 0.
        self._signatures = strip.signatures(regions) if self._wide else signatures
        self._cards = tuple(
            DetectedHudCard(i, m.augment_id, m.name if m.known_untracked else texts[i], m.score, regions[i])
            for i, m in enumerate(matches)
        )
        return HudScanResult(True, self._cards)
