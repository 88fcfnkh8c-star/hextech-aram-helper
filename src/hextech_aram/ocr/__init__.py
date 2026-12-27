"""本地海克斯卡片识别与词典匹配。"""

from .augment_matcher import AugmentMatch, AugmentMatcher
from .game_scanner import GameAugmentScanner, HudScanResult
from .winrt_ocr import OcrLine, WinRtOcrEngine, capture_screen, capture_screen_regions

__all__ = ["AugmentMatch", "AugmentMatcher", "GameAugmentScanner", "HudScanResult",
           "OcrLine", "WinRtOcrEngine", "capture_screen", "capture_screen_regions"]
