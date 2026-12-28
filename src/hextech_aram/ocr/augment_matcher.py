"""从带空格、换行与说明文字的 OCR 结果中定位海克斯名称。"""

import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, replace
from difflib import SequenceMatcher
from unicodedata import normalize

from ..models import AugmentMeta

HIGH_CONFIDENCE = 0.85
TITLE_SEGMENT_CONFIDENCE = 0.96
_TITLE_DELIMITERS = re.compile(r"[:\-—–·()\[\]【】\r\n]+")
_TITLE_ANNOTATION = re.compile(r"\([^()]*\)|\[[^\[\]]*\]|【[^【】]*】")
_PROSE_PREFIXES = (
    "获得", "造成", "提升", "增加", "提供", "触发", "使用", "释放", "施放", "恢复", "回复",
    "每秒", "每隔", "你的", "目标", "敌人", "敌方", "友军", "伤害", "加成", "效果", "额外",
    "降低", "减少", "冷却", "技能", "攻击", "移动", "生命", "护盾", "暴击", "属性",
)


def normalize_text(text: str) -> str:
    return "".join(ch for ch in normalize("NFKC", text).casefold() if ch.isalnum())


def title_segments(text: str) -> dict[str, str]:
    """技能名可在卡名前后。保留标点两侧的完整片段，兼容 WinRT 在汉字间添加的空格。"""
    parts = _TITLE_DELIMITERS.split(normalize("NFKC", text))
    if len(parts) == 1:
        # 没有明确分隔符时，仅接受“卡名 技能名”两段，避免提取说明中的短卡名。
        tokens = parts[0].split()
        if len(tokens) == 2:
            parts = tokens
    return {normalize_text(part): part for part in parts if part.strip()}


def _display_form(text: str) -> str:
    """保留标点，用于区分“罪恶快感”和“罪恶快感！”等同形名称。"""
    return "".join(normalize("NFKC", text).casefold().split())


@dataclass(frozen=True, slots=True)
class AugmentMatch:
    augment: AugmentMeta | None = None
    score: float = 0.0
    known_untracked: bool = False
    matched_name: str = ""
    exact_title: bool = False

    @property
    def augment_id(self) -> int | None:
        return self.augment.augment_id if self.augment else None

    @property
    def name(self) -> str:
        if self.augment is not None:
            return self.augment.name
        return self.matched_name if self.known_untracked else ""

    @property
    def matched(self) -> bool:
        return self.augment is not None

    @property
    def recognized(self) -> bool:
        return self.matched or self.known_untracked

    @property
    def low_confidence(self) -> bool:
        return self.score < HIGH_CONFIDENCE


def deduplicate_matches(matches: list[AugmentMatch]) -> list[AugmentMatch]:
    """保留原卡位，同一统计 ID 或同一补充名仅保留最高置信度结果。"""
    unique = matches.copy()
    seen = set()
    for index in sorted(range(len(matches)), key=lambda i: matches[i].score, reverse=True):
        match = matches[index]
        if not match.recognized:
            continue
        key = match.augment_id if match.matched else match.name
        if key in seen:
            unique[index] = AugmentMatch()
        seen.add(key)
    return unique


def is_partial_title(short: AugmentMatch, complete: AugmentMatch) -> bool:
    """整行和整段完全命中的分差只有 0.01，不能让断行片段覆盖完整标题。"""
    if not short.recognized or complete.score < .99:
        return False
    part, whole = normalize_text(short.name), normalize_text(complete.name)
    return bool(part) and part != whole and part in whole


def _score(name: str, text: str, lines: set[str]) -> float:
    if text == name:
        return 1.0
    if name in lines:
        return 0.99
    if name in text:
        # “属性”“力量”等也常出现在说明文字中，短名称需人工确认。
        return 0.97 if len(name) >= 3 else 0.72
    if len(name) < 3 or len(text) < 2:
        return 0.0

    # 用最长相同片段定位标题，只比较附近的字，避免整段说明稀释相似度。
    anchor = SequenceMatcher(None, name, text, autojunk=False).find_longest_match()
    if not anchor.size:
        return 0.0
    start = anchor.b - anchor.a
    window = text[max(0, start):start + len(name)]
    overlap = (Counter(name) & Counter(window)).total() / len(name)
    sequence = SequenceMatcher(None, name, window).ratio()
    return 0.7 * sequence + 0.3 * overlap


class AugmentMatcher:
    def __init__(self, augments: list[AugmentMeta], extra_names: Iterable[str] = ()):
        self._entries = [
            (name, _display_form(aug.name), aug)
            for aug in augments if (name := normalize_text(aug.name))
        ]
        # 补充名只用于 OCR，不进入需要统计 ID 的手动搜索和推荐。
        tracked = {name for name, _, _ in self._entries}
        self._short_titles = {name: aug for name, _, aug in self._entries if len(name) == 2}
        self._extra_names: dict[str, str] = {}
        self._symbols: dict[str, str] = {}
        for label in extra_names:
            name = normalize_text(label)
            if name and name not in tracked:
                self._extra_names.setdefault(name, label.strip())
            elif _display_form(label) == "???":
                # loader 已核对 1424 的来源。标点不能参与子串、模糊或跨行匹配。
                self._symbols["???"] = label.strip()
        self._titles = tracked | self._extra_names.keys()

    def may_wrap(self, match: AugmentMatch) -> bool:
        """已命中的一行仍可能是较长卡名的一部分。"""
        part = normalize_text(match.name)
        return bool(part) and any(part != name and part in name for name in self._titles)

    def _title_lines(self, text: str) -> set[str]:
        """完整的相邻两行与单行同分，允许断行另一侧夹带角标或说明。"""
        rows = [normalize_text(line) for line in text.splitlines()]
        lines = set(rows)
        for a, b in zip(rows, rows[1:]):
            if not a or not b:
                continue
            pair = a + b
            if pair in self._titles:
                lines.add(pair)
            elif a in self._titles or b in self._titles:
                # 只延伸同一断行处的精确片段，不抬高说明中其他名称的分数。
                lines.update(name for name in self._titles
                             if (name.startswith(a) and pair.startswith(name))
                             or (name.endswith(b) and pair.endswith(name)))
        return lines

    def match(self, text: str) -> AugmentMatch:
        clean = normalize_text(text)
        if not clean:
            if len(text.strip().splitlines()) == 1 and (label := self._symbols.get(_display_form(text))):
                return AugmentMatch(score=1., known_untracked=True, matched_name=label, exact_title=True)
            return AugmentMatch()
        if label := self._extra_names.get(clean):
            return AugmentMatch(score=1., known_untracked=True, matched_name=label, exact_title=True)
        lines = self._title_lines(text)
        display = _display_form(text)
        chars = set(clean)
        best_rank = (0.0, 0, 0)
        best = AugmentMatch()
        for name, label, meta in self._entries:
            if chars.isdisjoint(name):
                continue
            score = _score(name, clean, lines)
            # 同分时优先长名称，例如“无限循环往复”中也包含“循环往复”。
            rank = (score, len(name), len(label) if label in display else 0)
            if score >= 0.60 and rank > best_rank:
                best_rank = rank
                best = AugmentMatch(meta, score, matched_name=meta.name, exact_title=name == clean or name in lines)
        if not best.low_confidence and not any(name in self._extra_names for name in lines):
            return best

        # 词库包含其他模式的名称。只接受完整出现的补充名，避免模糊猜测触发 HUD。
        score, _, label = max(
            ((_score(name, clean, lines), len(name), label)
             for name, label in self._extra_names.items() if name in clean),
            default=(0.0, 0, ""),
        )
        extra = AugmentMatch(score=score, known_untracked=True, matched_name=label, exact_title=score >= .99)
        if score > best.score or is_partial_title(best, extra):
            return extra
        return best

    def match_title(self, text: str) -> AugmentMatch:
        """仅供已定位的标题行使用。整卡说明仍走保守的 match。"""
        lines = len(text.strip().splitlines())
        if lines > 2:
            return self.match(text)
        # 括号内的技能可能独占一行并精确命中另一张卡，优先核对括号外的完整标题。
        normalized = normalize("NFKC", text).strip()
        outer = _TITLE_ANNOTATION.sub(" ", normalized).strip() or normalized
        clean = normalize_text(outer)
        if outer != normalized and clean in self._titles:
            return replace(self.match(outer), score=TITLE_SEGMENT_CONFIDENCE, exact_title=True)
        best = self.match(text)
        if best.exact_title:
            return best
        segments = title_segments(outer)
        names = segments.keys() & self._titles
        if len(names) > 1:
            # OCR 可能把相邻两列读成一行，不能按子串长度猜其中一张。
            return AugmentMatch()
        if lines == 1 and len(clean) >= 4:
            # 只纠正唯一的等长单字替换；与统计名或另一补充名有歧义则放弃。
            near = [name for name in self._titles if len(name) == len(clean)
                    and sum(a != b for a, b in zip(name, clean)) == 1]
            if len(near) == 1 and (label := self._extra_names.get(near[0])):
                return AugmentMatch(score=.90, known_untracked=True, matched_name=label)
        # 完整卡名和上面的整名纠错优先，避免把「任务：…」错认成冒号后的另一张卡。
        if len(names) == 1:
            name = names.pop()
            if any(part.startswith(_PROSE_PREFIXES) for part in segments if part != name):
                return AugmentMatch()
            if len(name) >= 2 and len(clean) <= len(name) + 8:
                if normalize_text(best.name) != name:
                    best = self.match(segments[name])
                return replace(best, score=TITLE_SEGMENT_CONFIDENCE, exact_title=True)
        if lines == 1 and len(clean) == 3:
            edges = {clean[:2], clean[1:]} & self._short_titles.keys()
            if len(edges) == 1:
                aug = self._short_titles[edges.pop()]
                return AugmentMatch(aug, .90, matched_name=aug.name)
        return best

    def match_card_texts(self, card_texts: list[str]) -> list[AugmentMatch]:
        return deduplicate_matches([self.match(text) for text in card_texts])

    def search(self, query: str, limit: int = 12, include_event_choices: bool = False) -> list[AugmentMeta]:
        """手动检索默认只查普通池，完整名和连续子串优先。"""
        term = normalize_text(query)
        if not term or limit <= 0:
            return []
        ranked = []
        display = _display_form(query)
        for name, label, meta in self._entries:
            if meta.is_event_choice and not include_event_choices:
                continue
            if term in name:
                score = 1 + len(term) / len(name)
            else:
                score = _score(name, term, set())
            if score >= 0.55:
                ranked.append((score, label == display, meta))
        ranked.sort(key=lambda row: row[:2], reverse=True)
        return [meta for _, _, meta in ranked[:limit]]
