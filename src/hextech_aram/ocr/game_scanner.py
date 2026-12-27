"""前台游戏三卡检测器。每个对局在同一 OCR 工作线程上顺序调用。"""

from collections.abc import Sequence
from dataclasses import dataclass
from time import monotonic
from typing import TYPE_CHECKING

from PIL import Image

from ..config import DEFAULT_CARD_TITLE_REGIONS, DEFAULT_OCR_REGIONS, OcrRegion
from ..models import DetectedHudCard
from .augment_matcher import (
    HIGH_CONFIDENCE, AugmentMatch, AugmentMatcher, deduplicate_matches, is_partial_title, normalize_text,
)
from .winrt_ocr import WinRtOcrEngine, capture_screen, region_boxes

if TYPE_CHECKING:
    from ..monitor.window_tracker import WindowRect

_MISS_TTL = 1.2
_PROBE_INTERVAL = 1.0
_PROBE_TOP, _PROBE_BOTTOM = .31, .50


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


def probe_regions_for(width: int, height: int, regions: Sequence[OcrRegion]) -> tuple[OcrRegion, ...]:
    """默认宽带探测允许整行标题上下偏移。自定义校准仍只探测原框。"""
    titles = title_regions_for(width, height, regions)
    if tuple(regions) != DEFAULT_CARD_TITLE_REGIONS:
        return titles
    return tuple((x, _PROBE_TOP, w, _PROBE_BOTTOM - _PROBE_TOP) for x, _, w, _ in titles)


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

    def retry_region(self, slot: int, band: OcrRegion) -> OcrRegion:
        """重随卡可能换行或平移，指纹与补识都覆盖原框和邻卡推断的标题带。"""
        x, y, w, h = self.regions[slot]
        sx, sy, sw, sh = band
        if abs(sx - x) * self.width < .5 and y <= sy and sy + sh <= y + h:
            return self.regions[slot]
        left = max(self.left / self.width, min(x, sx))
        top = max(self.top / self.height, min(y, sy))
        right = min((self.left + self.image.width) / self.width, max(x + w, sx + sw))
        bottom = min((self.top + self.image.height) / self.height, max(y + h, sy + sh))
        return left, top, right - left, bottom - top

    def signatures(self, regions) -> tuple[bytes, ...]:
        from .preprocess import compute_frame_signature

        return tuple(compute_frame_signature(self.crop(region)) for region in regions)


def _capture_strip(source: "Image.Image | WindowRect", regions, wide, exclude_rects=()) -> _Strip:
    width, height = source.width, source.height
    regions = title_regions_for(width, height, regions)
    if wide:
        half = .34 * _content_scale(width, height)
        left, right = round((.5 - half) * width), round((.5 + half) * width)
        top, bottom = round(_PROBE_TOP * height), round(_PROBE_BOTTOM * height)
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


def _column_titles(column: list[_Hit], width: float, matcher: AugmentMatcher):
    """先合并同列、字号接近且紧邻的两行。只有精确的完整卡名才能替换原行。"""
    column.sort(key=lambda hit: hit.y)
    covered = set()
    for i, (upper, lower) in enumerate(zip(column, column[1:])):
        height = max(upper.h, lower.h)
        if (min(upper.h, lower.h) < .65 * height or abs(upper.x - lower.x) > .3 * width
                or not .65 * height <= lower.y - upper.y <= 1.8 * height
                or not normalize_text(upper.text) or not normalize_text(lower.text)):
            continue
        text = upper.text + "\n" + lower.text
        match = matcher.match(text)
        extends_line = is_partial_title(upper.match, match) or is_partial_title(lower.match, match)
        if match.score == 1. or (extends_line and len(normalize_text(text)) <= len(normalize_text(match.name)) + 1):
            top, bottom = upper.y - upper.h / 2, lower.y + lower.h / 2
            yield _Hit(upper.slot, text, match, (upper.x + lower.x) / 2, (top + bottom) / 2, bottom - top)
            covered.update((i, i + 1))
    for i, hit in enumerate(column):
        if (i not in covered and hit.match.recognized and not hit.match.low_confidence
                and len(normalize_text(hit.text)) <= len(normalize_text(hit.match.name)) + 1):
            yield hit


def _title_lines(strip, engine):
    """先按位置排除无关文字，保留旧词典未命中的行以便同步后重匹配。"""
    centers = [x + w / 2 for x, _, w, _ in strip.regions]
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
        yield slot, line.text, x, y, h


def _title_row(lines, regions, matcher) -> dict[int, _Hit]:
    """按行聚合，防止把不同高度的说明、角标和标题拼成三选一。"""
    columns = [[] for _ in regions]
    for slot, text, x, y, h in lines:
        columns[slot].append(_Hit(slot, text, matcher.match_title(text), x, y, h))
    candidates = [hit for i, column in enumerate(columns)
                  for hit in _column_titles(column, regions[i][2], matcher)]
    best = {}
    best_rank = ()
    candidates.sort(key=lambda hit: (hit.match.score, hit.h), reverse=True)
    for first in candidates:
        row = {}
        names = set()
        for hit in candidates:
            if (0 <= hit.y - first.y <= .4 * (first.h + hit.h)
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


@dataclass(frozen=True, slots=True)
class _TitleReading:
    lines: tuple[tuple[int, str, float, float, float], ...]
    regions: tuple[OcrRegion, ...]
    crops: tuple[str, ...]

    def match(self, matcher, row=None):
        if row is None:
            row = _title_row(self.lines, self.regions, matcher)
        texts = list(self.crops)
        matches = [matcher.match_title(text) for text in texts]
        for i, hit in row.items():
            if (is_partial_title(matches[i], hit.match)
                    or (hit.match.score >= matches[i].score and not is_partial_title(hit.match, matches[i]))):
                texts[i], matches[i] = hit.text, hit.match
        return texts, deduplicate_matches(matches)


def _read_wide(strip, engine, matcher, *, probe=False, unresolved=()):
    lines = tuple(_title_lines(strip, engine))
    row = _title_row(lines, strip.regions, matcher)
    regions = list(strip.regions)
    retry_regions = list(strip.regions)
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
            crop_height = min(.085, height * 2.2)
            band = (x + dx, cy - crop_height / 2, w, crop_height)
            retry_regions[i] = strip.retry_region(i, band)
            if not strip.blocked((x + dx + w / 2) * strip.width, cy * strip.height):
                if i in unresolved:
                    regions[i] = band = retry_regions[i]
                else:
                    regions[i] = (x + dx, cy - height / 2, w, height)
                texts[i], = _read_crops(engine, matcher, [strip.crop(band)])

    reading = _TitleReading(lines, strip.regions, tuple(texts))
    texts, matches = reading.match(matcher, row)
    for i, hit in row.items():
        if matches[i] is hit.match:
            w = regions[i][2]
            regions[i] = (hit.x - w / 2, hit.y - hit.h / 2, w, hit.h)
    for i, match in enumerate(matches):
        if match.low_confidence:
            regions[i] = retry_regions[i]
    return texts, matches, regions, reading


def recognize_title_reading(image: Image.Image, engine, matcher):
    """F8 和导入保留定位后的标题原文，数据同步后可重新匹配，无需再次抓图。"""
    strip = _capture_strip(image, DEFAULT_CARD_TITLE_REGIONS, True)
    _, matches, _, reading = _read_wide(strip, engine, matcher)
    return reading, matches


def recognize_title_matches(image: Image.Image, engine, matcher) -> list[AugmentMatch]:
    return recognize_title_reading(image, engine, matcher)[1]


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
        from .preprocess import has_title_texture, is_flashing, is_likely_augment_strip, signature_changed

        strip = _capture_strip(image_or_rect, self.regions, self._wide, exclude_rects)
        regions = strip.regions
        # 命中后只检查实际标题行；未识别的卡位仍保留完整校准框和定时重试。
        unresolved = [card.slot_index for card in self._cards if card.confidence < HIGH_CONFIDENCE]
        if self.active:
            samples = [card.rect_ratio for card in self._cards]
        elif self._wide:
            samples = probe_regions_for(strip.width, strip.height, self.regions)
        else:
            samples = regions
        signatures = strip.signatures(samples)
        now = monotonic()
        retry = (not self.active or bool(unresolved)) and now >= max(self._probe_at, self._miss_until)
        changed = [i for i, sig in enumerate(signatures) if force or not self._signatures
                   or signature_changed(self._signatures[i], sig)]
        if not changed and not retry:
            self._misses = 0
            return HudScanResult(self.active, self._cards, reused=True)
        if changed:
            # 负缓存只约束同一帧。淡入结束后即使仍在冷却，也重新检查清晰标题。
            if self._miss_until and not self.active:
                self._probe_at = 0.
            self._miss_until = 0.
            self._retried_crops = False

        titles = [strip.crop(r) for r in regions]
        likely = force or sum(map(is_likely_augment_strip, titles)) >= 2
        probe = not likely
        if probe:
            textured = has_title_texture(signatures)
            if not self._wide and self.regions == DEFAULT_CARD_TITLE_REGIONS and not self._signatures:
                # 旧引擎的默认框保留首次预筛等待，随后与校准框共用低频探测。
                self._probe_at = now + _MISS_TTL
            if is_flashing(self._signatures, signatures) or (not textured and (self.active or not self._wide)):
                return self._miss(signatures)
            if now < self._probe_at and not (unresolved and changed == unresolved):
                # 两个标题仍在原位时允许单卡动画；多卡同时消失则独立累计失配。
                if self.active and len(changed) == 1:
                    self._misses = 0
                    return HudScanResult(True, self._cards, reused=True)
                return self._miss(signatures)
            # 预筛与宽带同时漏掉暗字时，静止一轮后允许三框增强一次。
            if self._wide and textured and not changed and not self._retried_crops:
                probe = False
                self._retried_crops = True

        self._probe_at = now + _PROBE_INTERVAL
        if self._wide:
            texts, matches, regions, _ = _read_wide(strip, self.ocr_engine, self.matcher,
                                                    probe=probe, unresolved=unresolved)
        else:
            # 自定义校准没有宽带识别，预筛失败时按探测间隔直接增强精裁。
            texts = [card.raw_text for card in self._cards] if self.active else [""] * 3
            slots = sorted(set(changed + unresolved)) if self.active else range(3)
            results = _read_crops(self.ocr_engine, self.matcher, [titles[i] for i in slots])
            for i, text in zip(slots, results, strict=True):
                texts[i] = text
            matches = deduplicate_matches([self.matcher.match_title(text) for text in texts])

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
