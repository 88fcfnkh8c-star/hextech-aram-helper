"""图标测试仅使用内存中的 HTTP 响应和独立临时目录。"""

from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from threading import Barrier, Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests
from PIL import Image

from hextech_aram.config import USER_AGENT
from hextech_aram.data.icons import IconCache

HERO_URL = "https://ddragon.leagueoflegends.com/cdn/16.24.1/img/champion/Ashe.png"
ITEM_URL = "https://game.gtimg.cn/images/lol/act/img/item/1001.png"
AUGMENT_URL = "https://raw.communitydragon.org/latest/augment"


def _response(status=200, body=None, location=None):
    response = requests.Response()
    response.status_code = status
    if body is None:
        png = BytesIO()
        Image.new("RGBA", (8, 8), "blue").save(png, format="PNG")
        body = png.getvalue()
    response.raw = BytesIO(body)
    if location:
        response.headers["Location"] = location
    return response


def test_cache_hit_version_and_sizes(tmp_path):
    session = Mock(spec=requests.Session)
    session.get.side_effect = [_response() for _ in range(5)]
    cache = IconCache(tmp_path, session)
    hero = SimpleNamespace(hero_id=22, icon_url=HERO_URL)
    first = cache.get_hero_icon(hero)
    assert IconCache(tmp_path, session).get_hero_icon(hero) == first
    session.get.assert_called_once()

    hero.icon_url = HERO_URL.replace("16.24.1", "16.24.2")
    item = SimpleNamespace(item_id=1001, icon=ITEM_URL)
    augment = SimpleNamespace(augment_id=1, small_icon_url=AUGMENT_URL + "-small.png",
                              large_icon_url=AUGMENT_URL + "-large.png")
    paths = {first, cache.get_hero_icon(hero), cache.get_item_icon(item),
             cache.get_augment_icon(augment), cache.get_augment_icon(augment, large=True)}
    assert len(paths) == 5
    for path in paths:
        assert path.is_relative_to(tmp_path)
        with Image.open(path) as image:
            image.verify()
    for call in session.get.call_args_list:
        assert call.kwargs["headers"]["User-Agent"] == USER_AGENT
        assert call.kwargs["allow_redirects"] is False


def test_redirects_and_untrusted_urls(tmp_path):
    session = Mock(spec=requests.Session)
    session.get.side_effect = [
        _response(302, location="/cdn/icon.png"), _response(),
        _response(302, location="https://localhost/icon.png"),
    ]
    cache = IconCache(tmp_path, session)
    assert cache.get_item_icon(SimpleNamespace(item_id=1001, icon=ITEM_URL))
    assert session.get.call_args_list[1].args[0] == "https://game.gtimg.cn/cdn/icon.png"
    assert cache.get_hero_icon(SimpleNamespace(hero_id=22, icon_url=HERO_URL)) is None
    for url in ("", "file:///icon.png", "http://game.gtimg.cn/icon.png",
                "https://game.gtimg.cn@localhost", "https://game.gtimg.cn.invalid"):
        assert cache.get_item_icon(SimpleNamespace(item_id=1, icon=url)) is None
    assert session.get.call_count == 3


@pytest.mark.parametrize("result", [requests.Timeout(), _response(404), _response(body=b"bad")])
def test_failed_download_leaves_no_file(tmp_path, result):
    session = Mock(spec=requests.Session)
    session.get.side_effect = [result]
    cache = IconCache(tmp_path, session)
    assert cache.get_hero_icon(SimpleNamespace(hero_id=22, icon_url=HERO_URL)) is None
    assert not list(tmp_path.iterdir())


def test_failed_publish_preserves_old_icon(tmp_path, monkeypatch):
    session = Mock(spec=requests.Session)
    session.get.side_effect = [_response(), _response()]
    cache = IconCache(tmp_path, session)
    hero = SimpleNamespace(hero_id=22, icon_url=HERO_URL)
    old = cache.get_hero_icon(hero)
    before = old.read_bytes()
    hero.icon_url += "?version=2"
    monkeypatch.setattr(Path, "replace", Mock(side_effect=PermissionError()))
    assert cache.get_hero_icon(hero) is None
    assert old.read_bytes() == before
    assert list(old.parent.iterdir()) == [old]


def test_only_owned_icon_temps_are_collected_and_writes_use_the_prefix(tmp_path, monkeypatch):
    items = tmp_path / "items"
    items.mkdir()
    junction = tmp_path / "heroes"
    junction.mkdir()
    stale = items / ".hexicon-old123.tmp"
    keep = (items / "user.tmp", items / ".hexicon-old.png", junction / stale.name, tmp_path / stale.name)
    for path in (*keep, stale):
        path.write_bytes(b"partial")
    monkeypatch.setattr(Path, "is_junction", lambda self: self == junction)
    session = Mock(spec=requests.Session)
    session.get.return_value = _response()
    cache = IconCache(tmp_path, session)
    assert not stale.exists() and all(path.read_bytes() == b"partial" for path in keep)
    replace = Path.replace
    writes = []

    def publish(temp, dest):
        writes.append(temp)
        return replace(temp, dest)

    monkeypatch.setattr(Path, "replace", publish)
    assert cache.get_item_icon(SimpleNamespace(item_id=1001, icon=ITEM_URL))
    temp, = writes
    assert temp.parent == items and temp.match(".hexicon-*.tmp") and not temp.exists()


@pytest.mark.parametrize("primary", [requests.Timeout(), _response(404), _response(body=b"broken")])
def test_dual_source_hero_and_repair_corrupt_cache(tmp_path, primary):
    session = Mock(spec=requests.Session)
    session.get.side_effect = [primary, _response(), _response()]
    cache = IconCache(tmp_path, session)
    hero = SimpleNamespace(hero_id=22, en_key="Ashe", icon_url=HERO_URL)
    path = cache.get_hero_icon(hero)
    cdn = "https://game.gtimg.cn/images/lol/act/img/champion/Ashe.png"
    assert [c.args[0] for c in session.get.call_args_list] == [cdn, HERO_URL]
    assert cache.get_champion_icon(22, hero) == cache.cached_icon("hero", 22, hero) == path
    assert session.get.call_count == 2
    path.write_bytes(path.read_bytes()[:40])
    assert cache.cached_icon("hero", 22, hero) is None
    assert IconCache(tmp_path, offline=True).get_champion_icon(22, hero) is None
    assert cache.get_champion_icon(22, hero) == path and cache.valid(path)
    assert session.get.call_args.args[0] == cdn and session.get.call_count == 3


def test_icons_use_independent_sessions_and_close_all(tmp_path, monkeypatch):
    sessions = []
    ready = Barrier(2)

    def create():
        session = Mock()
        session.get.side_effect = lambda *args, **kwargs: _response()
        sessions.append(session)
        return session

    def fetch(i):
        ready.wait(timeout=3)
        for j in range(2):
            assert cache.get_item_icon(SimpleNamespace(item_id=i * 10 + j, icon=ITEM_URL))

    monkeypatch.setattr(requests, "Session", create)
    cache = IconCache(tmp_path)
    with ThreadPoolExecutor(2) as workers:
        list(workers.map(fetch, [1, 2]))
    assert len(sessions) == 2
    cache.close()
    cache.close()
    for session in sessions:
        assert session.get.call_count == 2
        assert session.get.call_args.kwargs["timeout"] == 6
        session.close.assert_called_once()


def test_stop_icon_download_between_chunks(tmp_path):
    stopping = Event()

    def chunks(size):
        yield b"first"
        stopping.set()
        yield b"second"
        pytest.fail("退出后继续读取图标")

    session = Mock(spec=requests.Session)
    response = _response()
    response.iter_content = chunks
    session.get.return_value = response
    cache = IconCache(tmp_path, session, stopping=stopping)
    assert cache.get_item_icon(SimpleNamespace(item_id=1001, icon=ITEM_URL)) is None
    assert not list(tmp_path.iterdir())
