"""从暗底发光字中提取标题。哨兵只处理原尺寸小图，命中后才放大。"""

import cv2
import numpy as np
from PIL import Image


def _gray(img: Image.Image | np.ndarray) -> np.ndarray:
    if isinstance(img, Image.Image):
        return np.asarray(img.convert("L"))
    return img if img.ndim == 2 else cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)


def compute_frame_signature(img: Image.Image | np.ndarray) -> bytes:
    """保留各处的亮度分布，避免只靠全图均值漏掉单卡换字。"""
    return cv2.resize(_gray(img), (80, 24), interpolation=cv2.INTER_AREA).tobytes()


def signature_changed(previous: bytes, current: bytes) -> bool:
    if previous == current:
        return False
    diff = cv2.absdiff(np.frombuffer(previous, np.uint8), np.frombuffer(current, np.uint8))
    # 忽略背景呼吸光和少量像素闪烁，但单个汉字的笔画变化也应触发。
    return np.count_nonzero(diff > 26) >= 8


def has_title_texture(signatures: tuple[bytes, ...]) -> bool:
    """增强探测至少要有两个非空白卡位，避免在黑屏或纯色遮罩上重复放大。"""
    return sum(max(sig) - min(sig) > 12 for sig in signatures) >= 2


def is_flashing(previous: tuple[bytes, ...], current: tuple[bytes, ...]) -> bool:
    """只抑制大面积明暗突变时的低频探测。下一帧仍与最新画面比较。"""
    if not previous:
        return False
    diff = cv2.absdiff(np.frombuffer(b"".join(previous), np.uint8),
                       np.frombuffer(b"".join(current), np.uint8))
    return np.count_nonzero(diff > 45) > .35 * diff.size


def is_likely_augment_strip(img: Image.Image | np.ndarray) -> bool:
    """寻找一行密集的亮色笔画，排除空白、均匀噪点及铺满画面的纹理。"""
    gray = _gray(img)
    if gray.size == 0 or gray.max() < 80:
        return False
    if np.count_nonzero(gray < 80) < .55 * gray.size:
        return False
    # 卡框和两侧战场容易引入分散亮边，只统计中央文字的亮侧笔画。
    dark = np.count_nonzero(gray < 32) > .58 * gray.size
    margin = gray.shape[1] // 5
    if margin:
        gray = gray[:, margin:-margin]
    gradient = np.abs(cv2.Sobel(gray, cv2.CV_16S, 1, 0))
    height, width = gray.shape
    # 仅两个暗字时，笔画少但集中在中央，外围没有铺满画面的战场纹理。
    weak = (gray >= 55) & (gradient > 90)
    if .05 * height <= np.count_nonzero(weak.sum(axis=1) >= 4) <= .45 * height:
        center = weak[:, width // 4:3 * width // 4]
        if np.count_nonzero(center) >= .85 * np.count_nonzero(weak):
            return True
    counts = ((gray >= 80) & (gradient > 140)).sum(axis=1)
    rows = np.count_nonzero(counts >= (8 if dark else 12))
    if not 0.055 * height <= rows <= 0.88 * height or counts.max() >= 0.6 * width:
        return False
    # 接近纯黑的卡底可放宽行集中度，允许低亮短名或上下平移后露出的多行文字。
    if dark and np.count_nonzero(counts >= 13) >= .05 * height:
        return True
    # 技能光圈和血条也有高亮边缘，但通常不会在同一行密集排列。
    # 用滑动窗口找最集中的一行，允许标题在校准框内上下偏移。
    span = max(1, round(height * .55))
    cumulative = np.cumsum(counts, dtype=np.int64)
    cumulative = np.insert(cumulative, 0, 0)
    strongest = (cumulative[span:] - cumulative[:-span]).max()
    return bool(counts.max() >= 20 and strongest >= cumulative[-1] * .76)


def enhance_title(img: Image.Image, *, binary: bool = False) -> Image.Image:
    """第一路保留原图灰阶，第二路抑制光晕、提取白底黑字。WinRT 接收 Gray8。"""
    gray = _gray(img)
    if not binary:
        hsv = cv2.cvtColor(np.asarray(img.convert("RGB")), cv2.COLOR_RGB2HSV)
        white = cv2.inRange(hsv, (0, 0, 145), (179, 85, 255))
        gold = cv2.inRange(hsv, (10, 60, 155), (39, 255, 255))
        # 其他彩色高亮标题仍保留亮度，避免单纯去饱和丢掉金色和冷色笔画。
        bright = cv2.bitwise_and(hsv[:, :, 2], cv2.bitwise_or(white, gold))
        gray = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 4)).apply(cv2.max(gray, bright))
    scale = min(2.5, 3800 / max(gray.shape))
    large = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    if binary:
        # 单次 Otsu 常把金色描边和白色字芯粘在一起。先分离暗底，再在前景内分离光晕。
        if cv2.mean(large)[0] > 128:
            large = cv2.bitwise_not(large)
        background, _ = cv2.threshold(large, 0, 255, cv2.THRESH_OTSU)
        foreground = large[large > background]
        threshold = background
        if foreground.size:
            core, _ = cv2.threshold(foreground, 0, 255, cv2.THRESH_OTSU)
            # 给抗锯齿的细笔画保留余量，避免丢失偏暗的部首。
            threshold = max(background, core * (0.90 if img.height > 100 else 0.98))
        _, large = cv2.threshold(large, threshold, 255, cv2.THRESH_BINARY_INV)
    return Image.fromarray(large)
