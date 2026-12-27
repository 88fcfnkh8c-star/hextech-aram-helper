"""WinRT 原始文本和行边界必须来自同一输入图像坐标系。"""

import json
import os
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont

from hextech_aram.ocr.winrt_ocr import OcrLine, WinRtOcrEngine


def test_line_coordinates_preserve_fractional_pixels(monkeypatch):
    image = Image.new("L", (300, 100))
    rows = [
        {"text": "心 灵 净 化", "x": 5.5, "y": 14, "w": 87, "h": 20.5},
        {"text": "虚 幻 武 器", "x": 172, "y": 15.5, "w": 86.5, "h": 20},
    ]
    text = "\n".join(row["text"] for row in rows)
    requests = []

    def exchange(request):
        requests.append(json.loads(request))
        return {"text": text, "lines": rows}

    with WinRtOcrEngine() as engine:
        monkeypatch.setattr(engine, "_exchange", exchange)
        assert engine.recognize_lines(image) == [
            OcrLine("心 灵 净 化", 5.5, 14, 87, 20.5),
            OcrLine("虚 幻 武 器", 172, 15.5, 86.5, 20),
        ]
        assert len(requests) == 1
        assert (requests[0]["width"], requests[0]["height"]) == image.size
        assert engine.recognize_image(image) == text


@pytest.mark.parametrize("rows", [None, "invalid", [{}], [{"text": "名称", "x": "nan"}]])
def test_invalid_ocr_line_response(monkeypatch, rows):
    with WinRtOcrEngine() as engine:
        monkeypatch.setattr(engine, "_exchange", lambda _: {"text": "", "lines": rows})
        with pytest.raises(ValueError, match="OCR"):
            engine.recognize_lines(Image.new("L", (40, 40)))


def test_real_winrt_empty_and_single_line_bounds():
    fonts = Path(os.environ["WINDIR"]) / "Fonts"
    font_path = next(path for path in (fonts / "msyh.ttc", fonts / "simhei.ttf") if path.exists())
    font = ImageFont.truetype(str(font_path), 54)
    image = Image.new("RGB", (680, 220), "white")
    draw = ImageDraw.Draw(image)
    with WinRtOcrEngine() as engine:
        assert engine.recognize_lines(image) == []
        draw.text((124, 65), "虚幻武器", fill="black", font=font)
        line, = engine.recognize_lines(image)
        assert line.text == engine.recognize_image(image)
        assert line.text.replace(" ", "") == "虚幻武器"
        # WinRT 对中文逐字分词，外接矩形要覆盖第一个和最后一个字。
        expected = draw.textbbox((124, 65), "虚幻武器", font=font)
        actual = line.x, line.y, line.x + line.w, line.y + line.h
        assert actual == pytest.approx(expected, abs=20)
