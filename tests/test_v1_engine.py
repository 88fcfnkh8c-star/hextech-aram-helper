"""v1 引擎集成验收。使用真实简体中文 WinRT OCR，不依赖联网或正在运行的游戏。"""

import ctypes
import json
import os
from ctypes import wintypes
from dataclasses import replace
from pathlib import Path
from random import Random
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import cv2
import mss
import numpy as np
import pytest
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageGrab

from hextech_aram.config import (
    APP_VERSION, DEFAULT_CARD_TITLE_REGIONS, DEFAULT_OCR_REGIONS, AppSettings,
)
from hextech_aram.data.repository import DataRepository
from hextech_aram.engine import Recommender
from hextech_aram.models import HeroAugmentStat
from hextech_aram.monitor.window_tracker import WindowRect, find_lol_game_window, peek_key_code
from hextech_aram.ocr import GameAugmentScanner, WinRtOcrEngine, capture_screen
from hextech_aram.ocr.preprocess import (
    compute_frame_signature, enhance_title, is_likely_augment_strip, signature_changed,
)
from hextech_aram.ocr.winrt_ocr import region_boxes


@pytest.fixture(scope="module")
def matcher():
    return DataRepository(offline=True).snapshot.matcher


def test_visual_packages_and_settings(tmp_path):
    assert mss.MSS and cv2.__version__ and APP_VERSION == "1.1.7"
    settings = AppSettings()
    assert settings.strategy == "balanced" and settings.hud_auto_scan and settings.hud_overlay_enabled
    assert settings.hud_label_position == "inside_bottom" and settings.hud_background_mode == "translucent"
    assert settings.peek_hotkey == "F1" and settings.corner_position == "top_right"
    assert settings.corner_trigger_enabled and settings.dock_to_client
    assert len(settings.card_title_regions) == 3
    for title, card in zip(settings.card_title_regions, DEFAULT_OCR_REGIONS):
        assert title[3] < card[3] and card[1] <= title[1] < title[1] + title[3] <= card[1] + card[3]
    path = tmp_path / "旧版.json"
    old = list(DEFAULT_OCR_REGIONS)
    old[0] = (.18, .24, .2, .52)
    path.write_text(json.dumps({"ocr_regions": old, "band": "mid", "ocr_hotkey": "Ctrl+F1"}), "utf-8")
    loaded = AppSettings.load(path)
    assert loaded.ocr_regions == old and loaded.card_title_regions == settings.card_title_regions
    assert loaded.ocr_hotkey == "Ctrl+F1" and loaded.peek_hotkey == "" and loaded.band == "mid"
    loaded.card_title_regions[0] = (.17, .39, .2, .09)
    loaded.peek_hotkey = "F11"
    loaded.strategy = "highroll"
    loaded.hud_overlay_enabled = loaded.hud_auto_scan = loaded.dock_to_client = False
    loaded.hud_label_position, loaded.hud_background_mode = "inside_top", "solid"
    loaded.corner_position, loaded.corner_trigger_enabled = "top_left", False
    loaded.save(path)
    assert AppSettings.load(path) == loaded
    path.write_text(json.dumps({"strategy": "x", "peek_hotkey": "f12", "corner_position": [],
                                "hud_auto_scan": 0, "card_title_regions": [[.9, .2, .3, .5]] * 3}), "utf-8")
    assert AppSettings.load(path) == settings
    for name, expected in ((" f2 ", "F2"), ("", ""), ("F8", ""), ("F9", ""), ("f10", "")):
        path.write_text(json.dumps({"peek_hotkey": name}), "utf-8")
        assert AppSettings.load(path).peek_hotkey == expected


@pytest.mark.parametrize("calibrate_cards", [False, True])
@pytest.mark.parametrize("calibrate_titles", [False, True])
def test_migrate_only_exact_legacy_defaults_independently(tmp_path, calibrate_cards, calibrate_titles):
    cards = [(x, .25, .19, .50) for x in (.19, .405, .62)]
    titles = [(x, .40, .19, .085) for x in (.19, .405, .62)]
    if calibrate_cards:
        cards[2] = (.620001, .25, .19, .50)
    if calibrate_titles:
        titles[1] = (.405, .400001, .19, .085)
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"ocr_regions": cards, "card_title_regions": titles}), "utf-8")
    settings = AppSettings.load(path)
    assert settings.ocr_regions == (cards if calibrate_cards else list(DEFAULT_OCR_REGIONS))
    assert settings.card_title_regions == (titles if calibrate_titles else list(DEFAULT_CARD_TITLE_REGIONS))
    settings.save(path)
    assert AppSettings.load(path) == settings


def test_mss_primary_and_client_screen_fallback(monkeypatch):
    calls = []

    class Screen:
        primary_monitor = {"left": 0, "top": 0, "width": 1, "height": 1}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def grab(self, box):
            calls.append(box)
            return SimpleNamespace(size=(1, 1), bgra=bytes([2, 4, 8, 255]))

    monkeypatch.setattr(mss, "MSS", Screen)
    rect = WindowRect(-400, 12, 1, 1)
    assert capture_screen().getpixel((0, 0)) == (8, 4, 2)
    assert capture_screen(rect).size == (1, 1)
    assert calls == [Screen.primary_monitor, (-400, 12, -399, 13)]

    def unavailable():
        raise OSError("模拟屏幕设备暂不可用")

    monkeypatch.setattr(mss, "MSS", unavailable)
    monkeypatch.setattr(ImageGrab, "grab", lambda **kwargs: calls.append(kwargs))
    capture_screen(rect)
    assert calls[-1] == {"bbox": (-400, 12, -399, 13), "all_screens": True}


def _popup(names, width=1920):
    height = width * 9 // 16
    font_path = Path(os.environ["WINDIR"]) / "Fonts" / "msyh.ttc"
    font = ImageFont.truetype(str(font_path), round(height * .031))
    base = Image.new("RGB", (width, height), "#243955")
    draw = ImageDraw.Draw(base, "RGBA")
    for x in range(-height, width, 13):
        draw.line((x, 0, x + height, height), fill=(145, 161, 199, 60), width=3)
    for name, region, ink in zip(names, DEFAULT_CARD_TITLE_REGIONS, ("#ffdc84", "#fffff0", "#ffebaa")):
        x, y, w, h = region
        left, right = round(x * width), round((x + w) * width)
        draw.rounded_rectangle((left - 3, height // 4, right + 3, height * 3 // 4),
                               radius=10, fill=(5, 17, 38, 190), outline="#9b793b", width=2)
        center = (round((x + w / 2) * width), round((y + h / 2) * height))
        draw.ellipse((center[0] - 22, center[1] - 122, center[0] + 22, center[1] - 78),
                     fill="#1f4467", outline="#ffd580", width=2)
        glow = Image.new("L", (right - left, round(h * height)))
        ImageDraw.Draw(glow).text((glow.width // 2, glow.height // 2), name, font=font, anchor="mm", fill=170)
        base.paste("#daa549", (left, center[1] - glow.height // 2, right, center[1] - glow.height // 2 + glow.height),
                   glow.filter(ImageFilter.GaussianBlur(4)))
        draw.text(center, name, font=font, anchor="mm", fill=ink, stroke_width=1, stroke_fill="#ca9f52")
        draw.text((center[0], round(.57 * height)), "获得技能急速", font=font, anchor="mm", fill="#a4bdd3")
    return base


def _battle(width):
    """在深色背景上叠加分散的技能光圈和血条。"""
    rng = Random(4)
    image = Image.new("RGB", (width, width * 9 // 16), "#1d3044")
    draw = ImageDraw.Draw(image)
    for index in range(130):
        x, y = rng.randrange(width), rng.randrange(image.height)
        r = rng.randint(8, 95)
        color = rng.choice(("#e89752", "#99b4ea", "#fe6468", "#ffd94e", "#408dc1"))
        draw.ellipse((x-r, y-r, x+r, y+r), outline=color, width=rng.randint(2, 7))
        if index % 4 == 0:
            draw.rectangle((x-45, y-50, x+45, y-41), fill="#72c15b", outline="#9bdf73")
    return image


@pytest.mark.parametrize("width", [1280, 1920, 2560])
def test_real_winrt_glowing_titles_refresh_and_clear(matcher, width, monkeypatch):
    names = ["尖端发明家", "泰坦的坚决", "珠光护手"]
    image = _popup(names, width)
    titles = [image.crop(box) for box in region_boxes(image.size, DEFAULT_CARD_TITLE_REGIONS)]
    assert all(map(is_likely_augment_strip, titles))
    enhanced = enhance_title(titles[0], binary=True)
    assert enhanced.getextrema() == (0, 255) and enhanced.getpixel((0, 0)) == 255
    assert abs(enhanced.width - 2.5 * titles[0].width) <= 1
    with WinRtOcrEngine() as engine:
        assert matcher.match(engine.recognize_image(enhanced)).name == names[0]
        calls = []
        real = engine.recognize_image

        def recognize(img):
            calls.append(img.size)
            return real(img)

        monkeypatch.setattr(engine, "recognize_image", recognize)
        wide = Mock(wraps=engine.recognize_lines)
        monkeypatch.setattr(engine, "recognize_lines", wide)
        scanner = GameAugmentScanner(engine, matcher)
        first = scanner.scan_frame(image)
        assert first.active and [card.augment_id for card in first.cards] == [1002, 1001, 1048], first
        assert all(card.confidence >= .85 for card in first.cards)
        assert [card.slot_index for card in first.cards] == [0, 1, 2]
        for card, (x, y, w, h) in zip(first.cards, DEFAULT_CARD_TITLE_REGIONS):
            left, top, width_ratio, line_h = card.rect_ratio
            assert left + width_ratio / 2 == pytest.approx(x + w / 2, abs=.005)
            assert top + line_h / 2 == pytest.approx(y + h / 2, abs=.005)
            assert 0 < line_h <= h
        count = len(calls)
        assert wide.call_count == 1 and count <= 6
        still = scanner.scan_frame(image.copy())
        assert still.active and still.reused and still.cards == first.cards and len(calls) == count
        assert wide.call_count == 1
        names[1] = "魔法飞弹"
        refreshed = scanner.scan_frame(_popup(names, width))
        assert refreshed.active and [c.augment_id for c in refreshed.cards] == [1002, 1133, 1048], refreshed
        assert wide.call_count == 2 and len(calls) - count <= 6
        count = len(calls)
        blank = Image.new("RGB", image.size)
        noise = Image.fromarray(np.random.default_rng(1).integers(0, 256, (image.height, width, 3), np.uint8))
        assert scanner.scan_frame(blank).active
        result = scanner.scan_frame(_battle(width))
        assert not result.active and result.cleared and not result.cards and len(calls) == count
        assert not scanner.scan_frame(noise).cleared and len(calls) == count
        assert wide.call_count == 2
        assert scanner.scan_frame(image).active
        assert scanner.scan_frame(blank).active
        assert scanner.scan_frame(blank).cleared
        assert not scanner.scan_frame(blank).cleared
        scanner.reset()
        assert not scanner.active


def test_binary_retry_selects_best_match_only(matcher, monkeypatch):
    img = Image.new("RGB", (100, 32), "#263146")
    ImageDraw.Draw(img).rectangle((35, 10, 65, 20), fill="white")
    results = iter(["尖端发明冢", "尖端发明家", "珠光护手", "泰坦坚决", ""])
    with WinRtOcrEngine() as engine:
        monkeypatch.setattr(engine, "recognize_image", lambda image: next(results))
        assert engine.recognize_cards_fast([img] * 3, matcher) == ["尖端发明家", "珠光护手", "泰坦坚决"]


def test_title_crop_retry_keeps_a_unique_supplemental_correction(matcher, monkeypatch):
    img = Image.new("L", (318, 92), 80)
    read = Mock(side_effect=["心灵净华", "", "口易损"])
    with WinRtOcrEngine() as engine:
        monkeypatch.setattr(engine, "recognize_image", read)
        assert engine.recognize_cards_fast([img, img], matcher) == ["心灵净华", "口易损"]
        assert read.call_count == 3


def test_dim_short_titles_and_moving_battle_probe_budget(matcher, monkeypatch):
    font = ImageFont.truetype(str(Path(os.environ["WINDIR"]) / "Fonts" / "msyh.ttc"), 20)
    short = Image.new("L", (318, 92), 12)
    ImageDraw.Draw(short).text((159, 46), "力量", font=font, fill=112, anchor="mm")
    assert is_likely_augment_strip(short)
    engine = Mock()
    engine.recognize_lines.return_value = []
    engine.recognize_cards_fast.return_value = ["", "", ""]
    clock = Mock()
    monkeypatch.setattr("hextech_aram.ocr.game_scanner.monotonic", clock)
    frame = _battle(1920)
    scanner = GameAugmentScanner(engine, matcher)
    for i in range(30):
        clock.return_value = i * .2
        assert not scanner.scan_frame(ImageChops.offset(frame, 17 * i, 5 * i)).active
    assert 1 <= engine.recognize_lines.call_count <= 6
    engine.recognize_cards_fast.assert_not_called()


def test_foreground_window_to_rankings(monkeypatch):
    """模拟副屏窗口和屏幕设备，真实跑通客户区裁剪、WinRT、槽位、双策略和总榜。"""
    repo = DataRepository(offline=True)
    api = Mock()
    api.GetForegroundWindow.return_value = 42
    api.IsIconic.return_value = False

    def window_class(hwnd, out, size):
        out.value = "RiotWindowClass"
        return len(out.value)

    def client_rect(hwnd, ptr):
        area = ctypes.cast(ptr, wintypes.LPRECT).contents
        area.right, area.bottom = 1920, 1080
        return True

    def screen_origin(hwnd, ptr):
        point = ctypes.cast(ptr, wintypes.LPPOINT).contents
        point.x, point.y = -1920, 10
        return True

    api.GetClassNameW.side_effect = window_class
    api.GetClientRect.side_effect = client_rect
    api.ClientToScreen.side_effect = screen_origin

    def owner(hwnd, out):
        ctypes.cast(out, wintypes.LPDWORD).contents.value = 1042
        return 1

    def process_path(handle, flags, target, size):
        target.value = r"C:\Riot\League of Legends.exe"
        return True

    api.GetWindowThreadProcessId.side_effect = owner
    api.QueryFullProcessImageNameW.side_effect = process_path
    hwnd, rect, foreground = find_lol_game_window(api, api)
    api.CloseHandle.assert_called_once_with(api.OpenProcess.return_value)
    assert hwnd == 42 and foreground and rect == WindowRect(-1920, 10, 1920, 1080)
    assert peek_key_code(AppSettings().peek_hotkey) == 0x70
    frame = _popup(["尖端发明家", "泰坦的坚决", "珠光护手"])

    def grab(bbox):
        left, top, right, bottom = bbox
        crop = frame.crop((left - rect.left, top - rect.top, right - rect.left, bottom - rect.top))
        assert crop.size == (1652, 205)
        return SimpleNamespace(size=crop.size, bgra=crop.tobytes("raw", "BGRX"))

    screen = MagicMock()
    screen.return_value.__enter__.return_value.grab.side_effect = grab
    monkeypatch.setattr(mss, "MSS", screen)
    with WinRtOcrEngine() as engine:
        hit = GameAugmentScanner(engine, repo.snapshot.matcher).scan_frame(rect)
    screen.return_value.__enter__.return_value.grab.assert_called_once()
    assert hit.active
    ids = [card.augment_id for card in hit.cards]
    assert ids == [1002, 1001, 1048]

    # 可手算的 50% 基准，黄金卡较稳，棱彩卡样本较少且上限更高。
    band = repo.bundle.bands["all"]
    band.heroes[1] = replace(band.heroes[1], win_rate=.5)
    band.hero_augments[1] = [
        HeroAugmentStat(2700, 1440, 1440 / 2700, False, 1, ids[0]),
        HeroAugmentStat(100, 60, .60, False, 1, ids[1]),
        HeroAugmentStat(700, 310, 310 / 700, False, 1, ids[2]),
    ]
    recommender = Recommender(repo)
    steady = recommender.recommend_augments(1, ids)
    upside = recommender.recommend_augments(1, ids, strategy="highroll")
    assert steady[0].augment_id == ids[0] and upside[0].augment_id == ids[1]
    for ranking in (steady, upside):
        assert [r.action_label for r in ranking] == ["首选", "可选", "建议重随"]
    stat, = recommender.list_global_augments(query="珠光护手")
    assert len(stat.top_heroes) == 10
    assert stat.total_games == sum(s.games for rows in band.hero_augments.values()
                                   for s in rows if s.augment_id == ids[2])


def test_forced_scan_deduplication_reset_and_strip_capture(matcher, monkeypatch):
    words = ["尖端发明家", "珠光护手", "珠光护手"]
    captured = []

    def capture(rect):
        captured.append(rect)
        return Image.new("RGB", (rect.width, rect.height))

    monkeypatch.setattr("hextech_aram.ocr.game_scanner.capture_screen", capture)
    ocr = SimpleNamespace(recognize_cards_fast=lambda images, matcher: words)
    scanner = GameAugmentScanner(ocr, matcher)
    rect = WindowRect(-1000, 70, 1000, 1000)
    assert not scanner.scan_frame(rect).active
    assert captured == [WindowRect(-768, 425, 536, 85)]
    hit = scanner.scan_frame(rect, force=True)
    assert hit.active and [c.augment_id for c in hit.cards] == [1002, 1048, None]
    words[1] = "尖端发明家"
    words[2] = ""
    assert scanner.scan_frame(rect, force=True).active
    assert scanner.scan_frame(rect, force=True).cleared
    scanner.reset()
    assert not scanner.scan_frame(rect, force=True).active
    assert not signature_changed(compute_frame_signature(Image.new("L", (300, 55), 20)),
                                 compute_frame_signature(Image.new("L", (300, 55), 23)))
