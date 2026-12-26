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


def is_likely_augment_strip(img: Image.Image | np.ndarray) -> bool:
    """寻找一行密集的亮色笔画，排除空白、均匀噪点及铺满画面的纹理。"""
    gray = _gray(img)
    if gray.size == 0 or gray.max() < 140:
        return False
    # 只统计亮侧边缘。横向多次明暗交替比单条卡框更像文字。
    edges = (gray >= 135) & (np.abs(cv2.Sobel(gray, cv2.CV_16S, 1, 0)) > 180)
    counts = edges.sum(axis=1)
    height, width = gray.shape
    rows = np.count_nonzero(counts >= max(5, min(10, width * 0.018)))
    if not 0.055 * height <= rows <= 0.88 * height or counts.max() >= 0.6 * width:
        return False
    # 技能光圈和血条也有高亮边缘，但通常不会在同一行密集排列。
    # 用滑动窗口找最集中的一行，允许标题在校准框内上下偏移。
    span = max(1, round(height * .55))
    cumulative = np.cumsum(counts, dtype=np.int64)
    cumulative = np.insert(cumulative, 0, 0)
    strongest = (cumulative[span:] - cumulative[:-span]).max()
    return bool(strongest >= cumulative[-1] * .76)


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
