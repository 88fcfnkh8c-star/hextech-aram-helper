"""本地海克斯卡片识别与词典匹配。"""

from .augment_matcher import AugmentMatch, AugmentMatcher
from .winrt_ocr import WinRtOcrEngine, capture_screen_regions

__all__ = ["AugmentMatch", "AugmentMatcher", "WinRtOcrEngine", "capture_screen_regions"]
