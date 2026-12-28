"""海克斯词典、屏幕预处理与 Windows 简体中文 OCR 实测。"""

import os
import subprocess
import sys
from pathlib import Path
from threading import Thread
from time import monotonic, sleep

import pytest
import mss
from PIL import Image, ImageDraw, ImageFont, ImageGrab

from hextech_aram.data.repository import DataRepository
from hextech_aram.ocr import AugmentMatcher, WinRtOcrEngine, capture_screen_regions
from hextech_aram.ocr.augment_matcher import TITLE_SEGMENT_CONFIDENCE, deduplicate_matches


@pytest.fixture(scope="module")
def matcher():
    return AugmentMatcher(DataRepository(offline=True).get_all_augments())


def test_normalized_and_embedded_titles(matcher):
    match = matcher.match("★ 尖 端·发 明 家！")
    assert match.augment_id == 1002 and match.score == 1 and not match.low_confidence
    assert matcher.match("回力 ｏＫ 镖").name == "回力OK镖"
    assert matcher.match("黄金 无限循环往复：你获得额外技能急速").name == "无限循环往复"
    assert matcher.match("【棱彩】\n珠 光 护 手\n你的技能可以暴击").name == "珠光护手"
    assert not matcher.match("   ！").matched
    assert not matcher.match("无法识别").matched


def test_multiline_skill_annotation_cannot_replace_exact_outer_title(matcher):
    match = matcher.match_title("快步（Q：\n超负荷）")
    assert match.augment_id == 2064 and match.name == "快步"
    assert match.exact_title and match.score == TITLE_SEGMENT_CONFIDENCE
    assert matcher.match_title("快步").score == 1.


def test_typo_and_omission(matcher):
    typo = matcher.match("海克斯  尖端发明冢  获得100装备急速")
    assert typo.name == "尖端发明家" and 0 < typo.score < 1 and typo.low_confidence
    omitted = matcher.match("泰坦坚决")
    assert omitted.name == "泰坦的坚决" and 0 < omitted.score < 1


def test_titles_differing_only_in_punctuation(matcher):
    plain = matcher.match("罪恶快感")
    marked = matcher.match("海克斯\n罪 恶 快 感 !\n获得加成")
    assert plain.name == "罪恶快感" and marked.name == "罪恶快感！"
    assert plain.augment_id != marked.augment_id
    assert matcher.search("罪恶快感!")[0] == marked.augment


def test_full_dictionary_with_card_noise(matcher):
    for aug in DataRepository(offline=True).get_all_augments():
        card = "【强化】" + " ".join(aug.name) + "  获得100装备急速"
        assert matcher.match(card).augment_id == aug.augment_id, card
    assert matcher.match("【强化】邦！获得加成").low_confidence


def test_deduplicate_preserving_card_slots(matcher):
    cards = matcher.match_card_texts(["尖端发明冢", "珠光护手", "尖端发明家"])
    assert not cards[0].matched and cards[0].low_confidence
    assert [m.name for m in cards[1:]] == ["珠光护手", "尖端发明家"]
    assert sum(m.matched for m in matcher.match_card_texts(["珠光护手"] * 3)) == 1


def test_untracked_titles_keep_official_names_and_distinct_slots():
    matcher = AugmentMatcher(DataRepository(offline=True).get_all_augments(),
                             extra_names=["心灵净化", "雪球扭蛋机", "暴击律动！"])
    first, second, third = matcher.match_card_texts(["心 灵·净 化", "雪球扭蛋机", "暴击律动！"])
    assert [first.name, second.name, third.name] == ["心灵净化", "雪球扭蛋机", "暴击律动"]
    for card in (first, second):
        assert card.recognized and card.known_untracked and not card.matched
        assert card.augment_id is None and card.augment is None and not card.low_confidence
        assert card.name == card.matched_name
    assert third.recognized and third.matched and not third.known_untracked and third.augment_id == 1328
    assert matcher.match("心灵净化\n暴击律动").augment_id == 1328
    original = [matcher.match(text) for text in ("强化：心灵净化", "心 灵 净 化", "")]
    unique = deduplicate_matches(original)
    assert [card.recognized for card in unique] == [False, True, False]
    assert unique[0].name == "" and unique[0].low_confidence and original[0].known_untracked


def test_manual_search(matcher):
    names = {meta.name for meta in matcher.search("珠 光")}
    assert {"珠光手镯", "珠光护手"} <= names
    assert matcher.search("尖瑞发明家")[0].augment_id == 1002
    assert len(matcher.search("升级", limit=2)) == 2
    assert not matcher.search("  ") and not matcher.search("光", limit=0)


@pytest.mark.parametrize("aid,name", [(3170, "重型"), (3171, "力量"), (3172, "鞭挞"), (3173, "厄运")])
def test_event_choices_are_hidden_from_search_but_recognized_in_game(matcher, aid, name):
    assert not any(meta.is_event_choice for meta in matcher.search(name))
    assert matcher.search(name, include_event_choices=True)[0].augment_id == aid
    assert matcher.match(name).augment_id == matcher.match_title(name).augment_id == aid


def test_capture_three_regions_in_one_frame(monkeypatch):
    def unavailable():
        raise mss.ScreenShotError("模拟无法使用高速截图")

    monkeypatch.setattr(mss, "MSS", unavailable)
    screen = Image.new("RGB", (300, 100), "black")
    draw = ImageDraw.Draw(screen)
    for index, gray in enumerate((80, 120, 160)):
        left = 100 * index
        draw.rectangle((left, 25, left + 99, 74), fill=(gray,) * 3)
        draw.rectangle((left, 25, left + 49, 74), fill=(gray + 40,) * 3)
    grabs = []

    def grab():
        grabs.append(1)
        return screen

    monkeypatch.setattr(ImageGrab, "grab", grab)
    cards = capture_screen_regions([(i / 3, 0.25, 1 / 3, 0.5) for i in range(3)])
    assert len(grabs) == 1 and len(cards) == 3
    for card, gray in zip(cards, (80, 120, 160)):
        assert card.size == (200, 100)
        assert card.getpixel((40, 50))[0] > gray + 40
        assert card.getpixel((160, 50))[0] < gray


def test_real_winrt_chinese_ocr_reuse_and_recovery(matcher, tmp_path):
    # 必须在安装简体中文 OCR 功能的 Windows 上实跑，缺字体或识别失败均报错。
    fonts = Path(os.environ["WINDIR"]) / "Fonts"
    font_path = next(path for path in (fonts / "msyh.ttc", fonts / "simhei.ttf") if path.exists())
    font = ImageFont.truetype(str(font_path), 54)
    names = ["尖端发明家", "泰坦的坚决", "珠光护手"]
    image = Image.new("RGB", (680, 380), "white")
    draw = ImageDraw.Draw(image)
    for index, name in enumerate(names):
        draw.text((32, 20 + 110 * index), name, fill="black", font=font)
    path = tmp_path / "三张海克斯.png"
    image.save(path)

    with WinRtOcrEngine() as engine:
        text = engine.recognize_image(image)
        matches = matcher.match_card_texts(text.splitlines())
        assert [m.name for m in matches] == names, text
        worker = engine._process
        assert worker.poll() is None
        assert engine.recognize_file(path) == text
        assert engine._process is worker
        # 模拟 OCR 宿主意外退出，下一次调用自动重启。
        worker.kill()
        worker.wait(timeout=3)
        assert engine.recognize_image(image) == text
        restarted = engine._process
        assert restarted is not worker
    engine.close()
    assert worker.poll() is not None and restarted.poll() is not None
    assert engine._process is None


def test_ocr_timeout_reaps_blocked_worker(monkeypatch):
    # 让子进程同时拒绝读写，覆盖大图堵塞 stdin 的情形。
    with WinRtOcrEngine(timeout=0.2) as engine:
        worker = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(10)"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, encoding="utf-8",
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        monkeypatch.setattr(engine, "_start", lambda: worker)
        with pytest.raises(TimeoutError, match="超时"):
            engine.recognize_image(Image.new("L", (512, 512)))
        assert engine._process is None and worker.poll() is not None


def test_close_terminates_worker_during_blocked_ocr(monkeypatch):
    engine = WinRtOcrEngine(timeout=10)
    worker = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(15)"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, encoding="utf-8",
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    monkeypatch.setattr(engine, "_start", lambda: worker)
    errors = []

    def recognize():
        try:
            engine.recognize_image(Image.new("L", (512, 512)))
        except OSError as exc:
            errors.append(exc)

    thread = Thread(target=recognize)
    thread.start()
    try:
        start = monotonic()
        while engine._process is None:
            assert monotonic() - start < 2
            sleep(.01)
        engine.close()
        thread.join(timeout=1)
        assert not thread.is_alive() and errors and monotonic() - start < 3
        assert worker.poll() is not None and engine._process is None
    finally:
        if worker.poll() is None:
            worker.kill()
        worker.wait(timeout=2)
