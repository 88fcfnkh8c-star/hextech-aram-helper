"""按需缓存英雄、装备和海克斯图标。网络或磁盘不可用时返回 None。"""

from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Event, Lock, local
from typing import TYPE_CHECKING
from urllib.parse import urljoin, urlsplit

import requests
from PIL import Image

from ..config import ICON_CACHE_DIR, USER_AGENT

if TYPE_CHECKING:
    from ..models import AugmentMeta, ChampionInfo, HeroStat, ItemMeta

_HOSTS = {"ddragon.leagueoflegends.com", "raw.communitydragon.org", "game.gtimg.cn"}
_MAX_BYTES = 4 * 1024 * 1024
_MAX_EDGE = 2048
_IMAGE_ERRORS = (OSError, ValueError, SyntaxError, Image.DecompressionBombError)
_TEMP_PREFIX = ".hexicon-"
_TEMP_LOCK = Lock()


def _clean_temporary_icons(root: Path):
    # 仅查看三个缓存目录的直接子文件。不递归、不跟随符号链接或 Windows 目录联接。
    if root.is_symlink() or root.is_junction():
        return
    with _TEMP_LOCK:
        for category in ("heroes", "items", "augments"):
            directory = root / category
            if directory.is_symlink() or directory.is_junction():
                continue
            for path in directory.glob(f"{_TEMP_PREFIX}*.tmp"):
                try:
                    if not path.is_symlink() and path.is_file():
                        path.unlink()
                except OSError:
                    continue


class IconCache:
    def __init__(self, cache_dir: Path = ICON_CACHE_DIR, session: requests.Session | None = None,
                 timeout: float | None = None, *, offline: bool = False, stopping: Event | None = None):
        self.cache_dir = Path(cache_dir)
        self._local = local()
        self._lock = Lock()
        self._sessions = [session] if session is not None else []
        self._initial = session
        self._closed = False
        self.stopping = stopping or Event()
        self.timeout = 6 if timeout is None else timeout
        self.augment_timeout = 10 if timeout is None else timeout
        self.offline = offline
        try:
            _clean_temporary_icons(self.cache_dir)
        except OSError:
            pass  # 缓存不可访问时仍能正常使用其它功能。

    def _session(self) -> requests.Session:
        with self._lock:
            if self._closed or self.stopping.is_set():
                raise InterruptedError()
            if not hasattr(self._local, "session"):
                if self._initial is not None:
                    self._local.session, self._initial = self._initial, None
                else:
                    self._local.session = requests.Session()
                    self._sessions.append(self._local.session)
            return self._local.session

    def close(self):
        with self._lock:
            self._closed = True
            sessions, self._sessions = self._sessions, []
            self._initial = None
        for session in sessions:
            session.close()

    @staticmethod
    def _hero_urls(hero):
        key = getattr(hero, "en_key", "")
        if isinstance(key, str) and key.isascii() and key.isalnum():
            yield f"https://game.gtimg.cn/images/lol/act/img/champion/{key}.png"
        if hero.icon_url:
            yield hero.icon_url

    def get_champion_icon(self, hero_id: int, hero: "ChampionInfo") -> Path | None:
        urls = tuple(self._hero_urls(hero))
        # 两个源共用原 Data Dragon 版本缓存，升级时仍会刷新头像。
        return self._get("heroes", hero_id, urls[-1], urls) if urls else None

    def get_hero_icon(self, hero: "HeroStat") -> Path | None:
        return self.get_champion_icon(hero.hero_id, hero)

    def get_item_icon(self, item: "ItemMeta") -> Path | None:
        return self._get("items", item.item_id, item.icon)

    def get_augment_icon(self, augment: "AugmentMeta", large: bool = False) -> Path | None:
        small_url, large_url = augment.small_icon_url, augment.large_icon_url
        url = (large_url or small_url) if large else (small_url or large_url)
        return self._get("augments", augment.augment_id, url)

    def _target(self, category, key, url):
        if type(key) is not int or not isinstance(url, str) or not url:
            return None
        digest = sha256(url.encode()).hexdigest()[:16]
        return self.cache_dir / category / f"{key}-{digest}.png"

    @staticmethod
    def valid(path: Path | None) -> bool:
        try:
            if path is None or not path.is_file() or path.stat().st_size > _MAX_BYTES:
                return False
            with Image.open(path, formats=("PNG",)) as image:
                if max(image.size) > _MAX_EDGE:
                    return False
                image.verify()
            with Image.open(path, formats=("PNG",)) as image:
                image.load()
            return True
        except _IMAGE_ERRORS:
            return False

    def cached_icon(self, kind: str, ident: int, info) -> Path | None:
        """只读磁盘，支持之前从任一头像源或大图回退写入的缓存。"""
        if kind == "hero":
            category, urls = "heroes", tuple(self._hero_urls(info))[-1:]
        elif kind == "item":
            category, urls = "items", (info.icon,)
        elif kind == "augment":
            category, urls = "augments", (info.small_icon_url, info.large_icon_url)
        else:
            return None
        for url in urls:
            path = self._target(category, ident, url)
            if self.valid(path):
                return path
        return None

    def _download(self, url: str, timeout: float) -> bytes | None:
        # 本地导入包中的链接也必须逐跳校验，避免自动跟随到任意主机。
        for _ in range(4):
            parsed = urlsplit(url)
            if parsed.scheme != "https" or parsed.netloc.lower() not in _HOSTS:
                return None
            with self._session().get(
                url, headers={"User-Agent": USER_AGENT},
                timeout=min(3, timeout) if "/champion/" in parsed.path else timeout,
                stream=True, allow_redirects=False,
            ) as response:
                if response.is_redirect:
                    url = urljoin(url, response.headers["Location"])
                    continue
                if response.status_code != 200:
                    return None
                body = bytearray()
                for chunk in response.iter_content(16 * 1024):
                    if self.stopping.is_set() or self._closed or len(body) + len(chunk) > _MAX_BYTES:
                        return None
                    body.extend(chunk)
                return bytes(body)
        return None

    def _get(self, category: str, key: int, url: str, sources=()) -> Path | None:
        target = self._target(category, key, url)
        if target is None:
            return None
        if self.valid(target):
            return target
        timeout = self.augment_timeout if category == "augments" else self.timeout
        for source in sources or (url,):
            if self.offline or self.stopping.is_set() or self._closed:
                return None
            try:
                raw = self._download(source, timeout)
                if self.stopping.is_set() or self._closed:
                    return None
                if not raw:
                    continue
                with Image.open(BytesIO(raw), formats=("PNG", "JPEG", "WEBP")) as image:
                    if max(image.size) > _MAX_EDGE:
                        continue
                    pixels = image.convert("RGBA")
                break
            except _IMAGE_ERRORS:
                continue
        else:
            return None
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            with _TEMP_LOCK:
                temp = NamedTemporaryFile(dir=target.parent, prefix=_TEMP_PREFIX, suffix=".tmp", delete=False)
                try:
                    with temp:
                        pixels.save(temp, format="PNG")
                    if self.stopping.is_set() or self._closed:
                        return None
                    Path(temp.name).replace(target)
                finally:
                    Path(temp.name).unlink(missing_ok=True)
            return target
        except _IMAGE_ERRORS:
            return None
