"""用常驻 Windows PowerShell 调用本机 WinRT 中文 OCR，图像只经匿名管道传递。"""

import json
import subprocess
from base64 import b64encode
from collections.abc import Sequence
from dataclasses import dataclass
from math import isfinite
from pathlib import Path
from threading import Event, Lock, Timer
from typing import TYPE_CHECKING, Self

from PIL import Image, ImageEnhance, ImageGrab

from ..config import DEFAULT_OCR_REGIONS, OcrRegion
from .augment_matcher import AugmentMatcher

if TYPE_CHECKING:
    from ..monitor.window_tracker import WindowRect


@dataclass(frozen=True, slots=True)
class OcrLine:
    """一行文字和所有单词的外接矩形，单位为传入图像的像素。"""

    text: str
    x: float
    y: float
    w: float
    h: float


def capture_screen(rect: "WindowRect | None" = None) -> Image.Image:
    """按物理像素截取屏幕区域，副屏允许负坐标。无指定区域时只截主屏。"""
    bbox = None
    if rect is not None:
        if rect.width <= 0 or rect.height <= 0:
            raise ValueError("截图区域过小")
        bbox = (rect.left, rect.top, rect.left + rect.width, rect.top + rect.height)
    try:
        import mss
    except (ImportError, OSError):
        pass
    else:
        try:
            with mss.MSS() as screen:
                shot = screen.grab(bbox or screen.primary_monitor)
                return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
        except (mss.ScreenShotError, OSError, AttributeError):
            pass
    return ImageGrab.grab(bbox=bbox, all_screens=True) if bbox else ImageGrab.grab()


def capture_screen_regions(regions: Sequence[OcrRegion] = DEFAULT_OCR_REGIONS,
                           rect: "WindowRect | None" = None) -> list[Image.Image]:
    """在同一帧按左边距、上边距、宽、高的比例裁卡，放大并增强文字对比度。"""
    with capture_screen(rect) as screen:
        return crop_regions(screen, regions)


def region_boxes(size: tuple[int, int], regions: Sequence[OcrRegion]) -> list[tuple[int, int, int, int]]:
    """完整截图和局部抓屏共用同一组客户区像素边界。"""
    if len(regions) not in (3, 4):
        raise ValueError("需要三个或四个海克斯卡片区域")
    boxes = []
    for x, y, w, h in regions:
        if not (0 <= x < x + w <= 1 and 0 <= y < y + h <= 1):
            raise ValueError("卡片区域超出屏幕")
        left, top = round(x * size[0]), round(y * size[1])
        right, bottom = round((x + w) * size[0]), round((y + h) * size[1])
        if left >= right or top >= bottom:
            raise ValueError("卡片区域过小")
        boxes.append((left, top, right, bottom))
    return boxes


def crop_regions(screen: Image.Image, regions: Sequence[OcrRegion]) -> list[Image.Image]:
    """导入的完整截图与实机截屏使用相同的校准比例和预处理。"""
    cards = []
    for box in region_boxes(screen.size, regions):
        crop = screen.crop(box)
        width, height = crop.size
        large = crop.resize((width * 2, height * 2), Image.Resampling.LANCZOS)
        cards.append(ImageEnhance.Contrast(large).enhance(1.6))
    return cards


# PowerShell 5.1 没有 await，启动时一次性绑定 WinRT 异步操作的 AsTask 重载。
_WORKER = r"""
$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
try {
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    $language = [Windows.Globalization.Language,Windows.Globalization,ContentType=WindowsRuntime]::new('zh-Hans-CN')
    $engine = [Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]::TryCreateFromLanguage($language)
    if (!$engine) { throw '请安装 Windows 简体中文 OCR 语言功能' }
    $bitmapType = [Windows.Graphics.Imaging.SoftwareBitmap,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
    $format = [Windows.Graphics.Imaging.BitmapPixelFormat,Windows.Graphics.Imaging,ContentType=WindowsRuntime]::Gray8
    $resultType = [Windows.Media.Ocr.OcrResult,Windows.Foundation,ContentType=WindowsRuntime]
    $asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.GetParameters().Length -eq 1 -and
        $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
    }).MakeGenericMethod($resultType)
} catch {
    $startupError = $_.Exception.Message
}
while ($null -ne ($line = [Console]::ReadLine())) {
    $bitmap = $null
    try {
        if ($startupError) { throw $startupError }
        $request = ConvertFrom-Json -InputObject $line
        $pixels = [Convert]::FromBase64String($request.pixels)
        $buffer = [System.Runtime.InteropServices.WindowsRuntime.WindowsRuntimeBufferExtensions]::AsBuffer($pixels)
        $bitmap = $bitmapType::CreateCopyFromBuffer($buffer, $format, $request.width, $request.height)
        $task = $asTask.Invoke($null, @($engine.RecognizeAsync($bitmap)))
        $result = $task.GetAwaiter().GetResult()
        $lines = @(foreach ($row in $result.Lines) {
            if (!$row.Words.Count) { continue }
            $left = [double]$request.width
            $top = [double]$request.height
            $right = $bottom = 0.0
            foreach ($word in $row.Words) {
                $rect = $word.BoundingRect
                $left = [Math]::Min($left, $rect.X)
                $top = [Math]::Min($top, $rect.Y)
                $right = [Math]::Max($right, $rect.X + $rect.Width)
                $bottom = [Math]::Max($bottom, $rect.Y + $rect.Height)
            }
            @{text = $row.Text; x = $left; y = $top; w = $right - $left; h = $bottom - $top}
        })
        $reply = @{text = ($result.Lines | ForEach-Object { $_.Text }) -join "`n"; lines = $lines}
    } catch {
        $reply = @{error = $_.Exception.Message}
    } finally {
        if ($bitmap) { $bitmap.Dispose() }
    }
    [Console]::WriteLine((ConvertTo-Json -Compress -Depth 3 -InputObject $reply))
}
"""


class WinRtOcrEngine:
    """按需启动子进程，串行复用。超时立即回收，管道断开时重启重试一次。"""

    def __init__(self, timeout: float = 10.0):
        if timeout <= 0:
            raise ValueError("OCR 超时必须大于零")
        self.timeout = timeout
        self._process: subprocess.Popen[str] | None = None
        self._lock = Lock()
        self._closing = Event()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args) -> None:
        self.close()

    def _stop(self) -> None:
        proc, self._process = self._process, None
        if proc is None:
            return
        with proc:
            try:
                proc.stdin.close()
                proc.wait(timeout=0.5)
            except (OSError, subprocess.TimeoutExpired):
                proc.kill()

    def close(self) -> None:
        # 识别线程可能在持锁写入或等待管道回复，必须先打断阻塞再等它释放锁。
        self._closing.set()
        proc = self._process
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
        with self._lock:
            self._stop()

    def _start(self) -> subprocess.Popen[str]:
        command = b64encode(_WORKER.encode("utf-16-le")).decode("ascii")
        return subprocess.Popen(
            ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", command],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            encoding="utf-8", creationflags=subprocess.CREATE_NO_WINDOW,
        )

    def _exchange(self, request: str) -> dict:
        if self._closing.is_set():
            raise InterruptedError("OCR 已关闭")
        if self._process is None or self._process.poll() is not None:
            self._stop()
            self._process = self._start()
        proc = self._process
        if self._closing.is_set():
            raise InterruptedError("OCR 已关闭")
        expired = Event()

        # 子进程假死也可能阻塞大截图的写入，计时覆盖读写两端。
        def abort() -> None:
            expired.set()
            proc.kill()

        timer = Timer(self.timeout, abort)
        timer.start()
        try:
            proc.stdin.write(request)
            proc.stdin.flush()
            line = proc.stdout.readline()
        except OSError:
            if not expired.is_set():
                raise
        finally:
            timer.cancel()
            timer.join()
        if expired.is_set():
            raise TimeoutError("WinRT 中文识别超时")
        if not line:
            raise BrokenPipeError("OCR 进程意外退出")
        reply = json.loads(line)
        if not isinstance(reply, dict):
            raise ValueError("OCR 响应格式错误")
        if "error" in reply:
            raise RuntimeError(f"WinRT 中文识别失败，{reply['error']}")
        if not isinstance(reply.get("text"), str):
            raise ValueError("OCR 响应缺少识别文本")
        return reply

    def _recognize(self, pil_image: Image.Image) -> dict:
        pixels = pil_image.convert("L").tobytes()
        request = json.dumps({
            "width": pil_image.width, "height": pil_image.height,
            "pixels": b64encode(pixels).decode("ascii"),
        }) + "\n"
        with self._lock:
            for attempt in range(2):
                try:
                    return self._exchange(request)
                except (OSError, ValueError, RuntimeError) as exc:
                    self._stop()
                    if self._closing.is_set() or attempt or isinstance(exc, (TimeoutError, RuntimeError)):
                        raise

    def recognize_image(self, pil_image: Image.Image) -> str:
        """传送连续单通道像素，按 WinRT 原始行序返回文本。"""
        return self._recognize(pil_image)["text"]

    def recognize_lines(self, pil_image: Image.Image) -> list[OcrLine]:
        """单次识别，返回原始行序及相对于图像左上角的像素坐标。"""
        rows = self._recognize(pil_image).get("lines")
        if not isinstance(rows, list):
            raise ValueError("OCR 响应缺少识别行")
        lines = []
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("text"), str):
                raise ValueError("OCR 行文本格式错误")
            coords = [row.get(key) for key in ("x", "y", "w", "h")]
            if not all(isinstance(v, (float, int)) and isfinite(v) for v in coords):
                raise ValueError("OCR 行坐标格式错误")
            line = OcrLine(row["text"], *coords)
            if line.w > 0 and line.h > 0:
                lines.append(line)
        return lines

    def recognize_file(self, path: Path | str) -> str:
        with Image.open(path) as image:
            return self.recognize_image(image)

    def recognize_cards_fast(self, images: Sequence[Image.Image], matcher: AugmentMatcher) -> list[str]:
        """仅对低置信标题再识别一次，逐卡保留匹配度更高的原始文本。"""
        from .preprocess import enhance_title

        texts = []
        for image in images:
            text = self.recognize_image(enhance_title(image))
            match = matcher.match_title(text)
            if match.low_confidence:
                retry = self.recognize_image(enhance_title(image, binary=True))
                if matcher.match_title(retry).score > match.score:
                    text = retry
            texts.append(text)
        return texts
