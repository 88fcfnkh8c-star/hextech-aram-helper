"""从带空格、换行与说明文字的 OCR 结果中定位海克斯名称。"""

from collections import Counter
from dataclasses import dataclass
from difflib import SequenceMatcher
from unicodedata import normalize

from ..models import AugmentMeta

HIGH_CONFIDENCE = 0.85


def normalize_text(text: str) -> str:
    return "".join(ch for ch in normalize("NFKC", text).casefold() if ch.isalnum())


def _display_form(text: str) -> str:
    """保留标点，用于区分“罪恶快感”和“罪恶快感！”等同形名称。"""
    return "".join(normalize("NFKC", text).casefold().split())


@dataclass(frozen=True, slots=True)
class AugmentMatch:
    augment: AugmentMeta | None = None
    score: float = 0.0

    @property
    def augment_id(self) -> int | None:
        return self.augment.augment_id if self.augment else None

    @property
    def name(self) -> str:
        return self.augment.name if self.augment else ""

    @property
    def matched(self) -> bool:
        return self.augment is not None

    @property
    def low_confidence(self) -> bool:
        return self.score < HIGH_CONFIDENCE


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
    def __init__(self, augments: list[AugmentMeta]):
        self._entries = [
            (name, _display_form(aug.name), aug)
            for aug in augments if (name := normalize_text(aug.name))
        ]

    def match(self, text: str) -> AugmentMatch:
        clean = normalize_text(text)
        if not clean:
            return AugmentMatch()
        lines = {normalize_text(line) for line in text.splitlines()}
        display = _display_form(text)
        best_rank = (0.0, 0, 0)
        best = AugmentMatch()
        for name, label, meta in self._entries:
            score = _score(name, clean, lines)
            # 同分时优先长名称，例如“无限循环往复”中也包含“循环往复”。
            rank = (score, len(name), len(label) if label in display else 0)
            if score >= 0.60 and rank > best_rank:
                best_rank = rank
                best = AugmentMatch(meta, score)
        return best

    def match_card_texts(self, card_texts: list[str]) -> list[AugmentMatch]:
        """保持卡位，重复命中只保留置信度最高的一张，避免猜测并不存在的卡。"""
        matches = [self.match(text) for text in card_texts]
        seen = set()
        for index in sorted(range(len(matches)), key=lambda i: matches[i].score, reverse=True):
            aug_id = matches[index].augment_id
            if aug_id in seen:
                matches[index] = AugmentMatch()
            seen.add(aug_id)
        return matches

    def search(self, query: str, limit: int = 12) -> list[AugmentMeta]:
        """手动检索允许只输入一两个字，完整名和连续子串优先。"""
        term = normalize_text(query)
        if not term or limit <= 0:
            return []
        ranked = []
        display = _display_form(query)
        for name, label, meta in self._entries:
            if term in name:
                score = 1 + len(term) / len(name)
            else:
                score = _score(name, term, set())
            if score >= 0.55:
                ranked.append((score, label == display, meta))
        ranked.sort(key=lambda row: row[:2], reverse=True)
        return [meta for _, _, meta in ranked[:limit]]
