"""前台游戏三卡、四卡检测器。每个对局在同一 OCR 工作线程上顺序调用。"""

from collections.abc import Sequence
from dataclasses import dataclass
from itertools import combinations
from time import monotonic
from typing import TYPE_CHECKING

from PIL import Image

from ..config import (
    DEFAULT_CARD_TITLE_REGIONS, DEFAULT_FOUR_CARD_OCR_REGIONS, DEFAULT_FOUR_CARD_TITLE_REGIONS,
    DEFAULT_OCR_REGIONS, OcrRegion,
)
from ..models import DetectedHudCard
from .augment_matcher import (
    HIGH_CONFIDENCE, AugmentMatch, AugmentMatcher, deduplicate_matches, is_partial_title,
    normalize_text,
)
from .winrt_ocr import WinRtOcrEngine, capture_screen, region_boxes

if TYPE_CHECKING:
    from ..monitor.window_tracker import WindowRect

_MISS_TTL = 1.2
_PROBE_INTERVAL = 1.0
_PROBE_TOP, _PROBE_BOTTOM = .31, .50
_STRIP_HALF_WIDTH = .43
_TITLE_DEFAULTS = (DEFAULT_CARD_TITLE_REGIONS, DEFAULT_FOUR_CARD_TITLE_REGIONS)


@dataclass(frozen=True, slots=True)
class HudScanResult:
    active: bool
    cards: tuple[DetectedHudCard, ...] = ()
    cleared: bool = False  # 仅从显示转为隐藏的那一帧发出
    reused: bool = False


def _content_scale(width: int, height: int) -> float:
    return 16 * height / (9 * width) if height > 0 and width > 1.85 * height else 1.


def resize_title_region(region: OcrRegion, old_size: tuple[int, int], new_size: tuple[int, int]) -> OcrRegion:
    """保留实测卡距，将自动定位的标题从旧客户区映射到新客户区。"""
    x, y, w, h = region
    scale = _content_scale(*new_size) / _content_scale(*old_size)
    if scale == 1:
        return region
    return .5 + (x - .5) * scale, y, w * scale, h


def _centered(width, height, regions, defaults):
    """超宽屏默认布局居于 16:9 画幅内。手动校准值始终相对整个客户区。"""
    scale = _content_scale(width, height)
    regions = tuple(regions)
    if regions not in defaults or scale == 1:
        return regions
    offset = (1 - scale) / 2
    return tuple((offset + x * scale, y, w * scale, h) for x, y, w, h in regions)


def title_regions_for(width: int, height: int, regions: Sequence[OcrRegion]) -> tuple[OcrRegion, ...]:
    return _centered(width, height, regions, _TITLE_DEFAULTS)


def probe_regions_for(width: int, height: int, regions: Sequence[OcrRegion]) -> tuple[OcrRegion, ...]:
    """默认宽带探测允许整行标题上下偏移。自定义校准仍只探测原框。"""
    titles = title_regions_for(width, height, regions)
    if tuple(regions) not in _TITLE_DEFAULTS:
        return titles
    return tuple((x, _PROBE_TOP, w, _PROBE_BOTTOM - _PROBE_TOP) for x, _, w, _ in titles)


def card_regions_for(width: int, height: int, regions: Sequence[OcrRegion]) -> tuple[OcrRegion, ...]:
    return _centered(width, height, regions, (DEFAULT_OCR_REGIONS, DEFAULT_FOUR_CARD_OCR_REGIONS))


@dataclass(slots=True)
class _Strip:
    """同一帧的宽带或自定义框外接矩形。原点、区域和遮挡均相对客户区。"""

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

    def retry_region(self, region: OcrRegion, band: OcrRegion) -> OcrRegion:
        """重随卡可能换行或平移，指纹与补识都覆盖原框和邻卡推断的标题带。"""
        x, y, w, h = region
        sx, sy, sw, sh = band
        if abs(sx - x) * self.width < .5 and y - .005 <= sy and sy + sh <= y + h + .005:
            return region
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
        half = _STRIP_HALF_WIDTH * _content_scale(width, height)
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
    column: int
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
            yield _Hit(upper.column, text, match, (upper.x + lower.x) / 2, (top + bottom) / 2, bottom - top)
            covered.update((i, i + 1))
    for i, hit in enumerate(column):
        if i in covered or not hit.match.recognized or hit.match.low_confidence:
            continue
        # 带技能注释的标题由 match_title 判定，不能再把注释内的卡名当作主标题。
        if hit.match.exact_title or len(normalize_text(hit.text)) <= len(normalize_text(hit.match.name)) + 1:
            yield hit


def _title_lines(strip, engine):
    """先按横坐标聚列。列号仅用于合并断行，找到标题行后才分配实际卡位。"""
    lines = []
    for line in engine.recognize_lines(strip.image):
        x, y = strip.left + line.x + line.w / 2, strip.top + line.y + line.h / 2
        if not strip.left <= x < strip.left + strip.image.width or strip.blocked(x, y):
            continue
        x, y, h = x / strip.width, y / strip.height, line.h / strip.height
        if .315 <= y <= .485 and .010 <= h <= .055:
            lines.append((x, y, h, line.text))
    left, column = -1., -1
    for x, y, h, text in sorted(lines):
        if x - left > .45 * strip.regions[0][2]:
            left, column = x, column + 1
        yield column, text, x, y, h


def _title_candidates(lines, width, matcher) -> list[_Hit]:
    columns = {}
    for column, text, x, y, h in lines:
        columns.setdefault(column, []).append(_Hit(column, text, matcher.match_title(text), x, y, h))
    return [hit for column in columns.values() for hit in _column_titles(column, width, matcher)]


def _fit_grid(hits, centers, *, tolerance, max_shift=0.):
    """仅枚举保序的卡位组合。丢失任意一到两张时仍能分辨缺的是哪张。"""
    best = float("inf"), ()
    for slots in combinations(range(len(centers)), len(hits)):
        offsets = [hit.x - centers[i] for hit, i in zip(hits, slots)]
        shift = sum(offsets) / len(offsets) if max_shift and offsets else 0.
        if abs(shift) > max_shift or any(abs(dx - shift) > tolerance for dx in offsets):
            continue
        best = min(best, (sum((dx - shift) ** 2 for dx in offsets), slots))
    return best


def _row_regions(hits, three, four, scale) -> tuple[float, tuple[OcrRegion, ...]] | None:
    """返回网格残差和补齐缺位后的布局。三卡小幅平移仍应接近画面中心。"""
    tolerance = .055 * scale
    normal = [x + w / 2 for x, _, w, _ in three]
    wide = [x + w / 2 for x, _, w, _ in four]
    tight = [.5 + (x - .5) * scale for x in (.223, .408, .592, .777)]
    three_error, three_slots = _fit_grid(hits, normal, tolerance=tolerance, max_shift=.04 * scale)
    four_error, slots = min(_fit_grid(hits, grid, tolerance=tolerance) for grid in (wide, tight))
    if not slots:
        return (three_error, three) if three_slots else None
    if len(hits) == 4:
        centers = [hit.x for hit in hits]
    else:
        step = (hits[-1].x - hits[0].x) / (slots[-1] - slots[0])
        step = min(.210 * scale, max(.184 * scale, step))
        start = sum(hit.x - i * step for hit, i in zip(hits, slots)) / len(hits)
        centers = [start + i * step for i in range(4)]
        # 连续三张也可能是四卡少了边卡。只要能在宽带内补读，就把该卡纳入后续监测。
        missing_edge = 3 if slots[0] == 0 else 0
        probe_edge = (slots in ((0, 1, 2), (1, 2, 3))
                      and abs(centers[missing_edge] - .5) <= _STRIP_HALF_WIDTH * scale)
        if not probe_edge and three_slots and three_error <= four_error + len(hits) * (.015 * scale) ** 2:
            return three_error, three
    regions = tuple((max(0., min(1. - w, cx - w / 2)), y, w, h)
                    for cx, (_, y, w, h) in zip(centers, four, strict=True))
    return four_error, regions


def _fit_best_row(lines, size, matcher) -> tuple[list[_Hit], tuple[OcrRegion, ...]]:
    """同一行可能混入说明或角标。先检查子集的卡距，再按命中数、分数和残差选行。"""
    three, four = (title_regions_for(*size, defaults) for defaults in _TITLE_DEFAULTS)
    scale, width = _content_scale(*size), three[0][2]
    candidates = sorted(_title_candidates(lines, width, matcher), key=lambda hit: hit.y)
    best, layout, best_rank = [], three, ()
    for i, first in enumerate(candidates):
        nearby = [hit for hit in candidates[i + 1:]
                  if hit.y - first.y <= max(.45 * (first.h + hit.h), .025)]
        for count in range(min(4, len(nearby) + 1), 0, -1):
            if count < len(best):
                break
            for rest in combinations(nearby, count - 1):
                row = sorted((first, *rest), key=lambda hit: hit.x)
                if (len({hit.match.name for hit in row}) < count
                        or any(a.column == b.column or b.x - a.x < .85 * width for a, b in zip(row, row[1:]))):
                    continue
                fit = _row_regions(row, three, four, scale) if count >= 2 else (0., three)
                if fit is None:
                    continue
                error, regions = fit
                rank = (count, sum(hit.match.score for hit in row), -error,
                        sum(hit.h for hit in row), -abs(first.y - .4))
                if rank > best_rank:
                    best, layout, best_rank = row, regions, rank
    return best, layout


def _slot_hits(hits, regions, *, strict=False) -> dict[int, _Hit]:
    centers = [x + w / 2 for x, _, w, _ in regions]
    tolerance = .5 if strict else .65
    row = {}
    for hit in hits:
        i = min(range(len(centers)), key=lambda slot: abs(hit.x - centers[slot]))
        distance = abs(hit.x - centers[i])
        if distance > tolerance * regions[i][2]:
            continue
        if i not in row or distance < abs(row[i].x - centers[i]):
            row[i] = hit
    return row


def _read_crops(engine, matcher, images):
    fast = getattr(engine, "recognize_cards_fast", None)
    if fast:
        return fast(images, matcher)
    from .preprocess import enhance_title

    return [engine.recognize_image(enhance_title(image, binary=True)) for image in images]


def _confident_count(matches):
    return sum(m.recognized and not m.low_confidence for m in matches)


def _read_crop_layout(strip, engine, matcher, *, prefer_four, probe):
    """孤立的宽带命中无法确定卡位，先只按各布局精裁的独立命中数比较。"""
    four = title_regions_for(strip.width, strip.height, DEFAULT_FOUR_CARD_TITLE_REGIONS)
    layouts = (four, strip.regions) if prefer_four else (strip.regions, four)
    best_rank = ()
    for layout in layouts:
        texts = _read_crops(engine, matcher, [strip.crop(r) for r in layout])
        if probe:
            return layout, texts
        matches = deduplicate_matches([matcher.match_title(text) for text in texts])
        rank = (_confident_count(matches), sum(m.score for m in matches), -len(layout))
        if rank > best_rank:
            best_rank, best = rank, (layout, texts)
        if rank[0] == len(layout):
            break
    return best


@dataclass(frozen=True, slots=True)
class _TitleReading:
    lines: tuple[tuple[int, str, float, float, float], ...]
    regions: tuple[OcrRegion, ...]
    crops: tuple[str, ...]
    size: tuple[int, int]
    localized: bool

    def match_for_regions(self, matcher, regions) -> list[AugmentMatch]:
        """按整卡补读的列重新分配宽带标题，不沿用另一种布局的精裁。"""
        hits, _ = _fit_best_row(self.lines, self.size, matcher)
        row = _slot_hits(hits, regions, strict=True)
        return deduplicate_matches([row[i].match if i in row else AugmentMatch() for i in range(len(regions))])

    def match(self, matcher, row=None):
        layout = self.regions
        if row is None:
            hits, fitted = _fit_best_row(self.lines, self.size, matcher)
            # 孤立命中无法判定卡数，保留当时精裁选出的布局。
            if len(hits) >= 2:
                layout = fitted
            row = _slot_hits(hits, layout, strict=len(hits) < 2)
        # 换词典后卡数可能改变，旧布局的精裁原文不能按列混用。
        texts = list(self.crops) if len(layout) == len(self.crops) == len(self.regions) else [""] * len(layout)
        matches = [matcher.match_title(text) for text in texts]
        for i, hit in row.items():
            # 单行不能定位卡距，只用它补齐精裁未能可靠识别的槽位。
            if len(row) < 2 and matches[i].recognized and not matches[i].low_confidence:
                continue
            if (is_partial_title(matches[i], hit.match)
                    or (hit.match.score >= matches[i].score and not is_partial_title(hit.match, matches[i]))):
                texts[i], matches[i] = hit.text, hit.match
        return texts, deduplicate_matches(matches)


@dataclass(slots=True)
class _WideScan:
    texts: list[str]
    matches: list[AugmentMatch]
    hud_regions: tuple[OcrRegion, ...]
    watch_regions: tuple[OcrRegion, ...]
    reading: _TitleReading


def _read_wide(strip, engine, matcher, *, probe=False, unresolved=(), prefer_four=False) -> _WideScan:
    lines = tuple(_title_lines(strip, engine))
    size = strip.width, strip.height
    hits, layout = _fit_best_row(lines, size, matcher)
    if len(hits) < 2 and (not probe or hits):
        layout, texts = _read_crop_layout(strip, engine, matcher, prefer_four=prefer_four, probe=probe)
    else:
        texts = [""] * len(layout)
    row = _slot_hits(hits, layout, strict=len(hits) < 2)
    hud_regions = list(layout)
    watch_regions = list(layout)
    if 2 <= len(row) < len(layout):
        # 由已读标题的实测中心推断每张缺卡位置，随整行的横向、纵向平移一起移动。
        dx = sum(hit.x - layout[i][0] - layout[i][2] / 2 for i, hit in row.items()) / len(row)
        cy = sum(hit.y for hit in row.values()) / len(row)
        missing = {}
        for i, (x, _, w, h) in enumerate(layout):
            if i in row:
                continue
            # HUD 始终沿用标题带高度。补识和指纹可以扩展到原框与偏移带的并集。
            band = (x + dx, cy - h / 2, w, h)
            hud_regions[i] = band
            watch_regions[i] = strip.retry_region(layout[i], band)
            if not strip.blocked((x + dx + w / 2) * strip.width, cy * strip.height):
                missing[i] = strip.crop(watch_regions[i] if i in unresolved else band)
        if missing:
            results = _read_crops(engine, matcher, list(missing.values()))
            for i, text in zip(missing, results, strict=True):
                texts[i] = text

    reading = _TitleReading(lines, layout, tuple(texts), size, localized=len(hits) >= 2)
    texts, matches = reading.match(matcher, row)
    for i, match in enumerate(matches):
        if i in row and match is row[i].match:
            hit = row[i]
            _, _, w, h = layout[i]
            line_h = min(hit.h, h)
            hud_regions[i] = (hit.x - w / 2, hit.y - line_h / 2, w, line_h)
            watch_regions[i] = (hit.x - w / 2, hit.y - hit.h / 2, w, hit.h)
        elif match.low_confidence:
            # 邻卡没有明显偏移时，缺位仍锚定原始校准框。
            if watch_regions[i] == layout[i]:
                hud_regions[i] = layout[i]
        elif i not in unresolved:
            # 首次精裁命中时监测实际读取的标题带，重试命中则保留整个补识范围。
            watch_regions[i] = hud_regions[i]
    return _WideScan(texts, matches, tuple(hud_regions), tuple(watch_regions), reading)


def recognize_title_reading(image: Image.Image, engine, matcher):
    """F8 和导入保留定位后的标题原文，数据同步后可重新匹配，无需再次抓图。"""
    strip = _capture_strip(image, DEFAULT_CARD_TITLE_REGIONS, True)
    scan = _read_wide(strip, engine, matcher)
    return scan.reading, scan.matches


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
        self._watch_regions: tuple[OcrRegion, ...] = ()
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
        self._watch_regions = ()
        self._misses = 0
        self._signatures = signatures
        return HudScanResult(False, cleared=cleared)

    def scan_frame(self, image_or_rect: "Image.Image | WindowRect", force: bool = False, *,
                   exclude_rects: Sequence["WindowRect"] = ()) -> HudScanResult:
        """排除矩形为虚拟桌面物理像素，传入 PIL 图时相对于图片左上角。"""
        from .preprocess import has_title_texture, is_flashing, is_likely_augment_strip, signature_changed

        strip = _capture_strip(image_or_rect, self.regions, self._wide, exclude_rects)
        regions = strip.regions
        # 指纹与上次实际识别范围保持一致，不依赖 HUD 显示框。
        unresolved = [card.slot_index for card in self._cards if card.confidence < HIGH_CONFIDENCE]
        if self.active:
            samples = self._watch_regions
        elif self._wide:
            samples = tuple(region for defaults in _TITLE_DEFAULTS
                            for region in probe_regions_for(strip.width, strip.height, defaults))
        else:
            samples = regions
        signatures = strip.signatures(samples)
        now = monotonic()
        retry = (not self.active or bool(unresolved)) and now >= max(self._probe_at, self._miss_until)
        previous = self._signatures if len(signatures) == len(self._signatures) else ()
        changed = [i for i, sig in enumerate(signatures) if force or not previous
                   or signature_changed(previous[i], sig)]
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
        likely_three = sum(map(is_likely_augment_strip, titles)) >= 2
        likely_four = False
        if self._wide and not likely_three:
            four = title_regions_for(strip.width, strip.height, DEFAULT_FOUR_CARD_TITLE_REGIONS)
            likely_four = sum(is_likely_augment_strip(strip.crop(r)) for r in four) >= 2
        likely = force or likely_three or likely_four
        probe = not likely and not (unresolved and retry and not changed)
        if probe:
            textured = has_title_texture(signatures)
            if not self._wide and self.regions == DEFAULT_CARD_TITLE_REGIONS and not self._signatures:
                # 旧引擎的默认框保留首次预筛等待，随后与校准框共用低频探测。
                self._probe_at = now + _MISS_TTL
            if is_flashing(previous, signatures) or (not textured and (self.active or not self._wide)):
                return self._miss(signatures)
            if now < self._probe_at and not (unresolved and changed == unresolved):
                # 两个标题仍在原位时允许单卡动画；多卡同时消失则独立累计失配。
                if self.active and len(changed) == 1:
                    self._misses = 0
                    return HudScanResult(True, self._cards, reused=True)
                return self._miss(signatures)
            # 预筛与宽带同时漏掉暗字时，静止一轮后允许精裁增强一次。
            if self._wide and textured and not changed and not self._retried_crops:
                probe = False
                self._retried_crops = True

        self._probe_at = now + _PROBE_INTERVAL
        if self._wide:
            scan = _read_wide(
                strip, self.ocr_engine, self.matcher, probe=probe, unresolved=unresolved,
                prefer_four=likely_four and not likely_three,
            )
            texts, matches, regions = scan.texts, scan.matches, scan.hud_regions
            watch_regions = scan.watch_regions
        else:
            # 自定义校准没有宽带识别，预筛失败时按探测间隔直接增强精裁。
            watch_regions = regions
            texts = [card.raw_text for card in self._cards] if self.active else [""] * len(regions)
            slots = sorted(set(changed + unresolved)) if self.active else range(len(regions))
            results = _read_crops(self.ocr_engine, self.matcher, [titles[i] for i in slots])
            for i, text in zip(slots, results, strict=True):
                texts[i] = text
            matches = deduplicate_matches([self.matcher.match_title(text) for text in texts])

        if _confident_count(matches) < 2:
            if likely:
                self._miss_until = now + _MISS_TTL
            return self._miss(signatures)

        self._misses = 0
        self._miss_until = 0.
        self._watch_regions = watch_regions
        self._signatures = strip.signatures(self._watch_regions) if self._wide else signatures
        self._cards = tuple(
            DetectedHudCard(i, m.augment_id, m.name if m.known_untracked else texts[i], m.score, regions[i])
            for i, m in enumerate(matches)
        )
        return HudScanResult(True, self._cards)
