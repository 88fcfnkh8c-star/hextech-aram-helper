"""项目路径、数据来源及可持久化的用户设置。"""

import json
import os
import re
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal, Self, get_args
from urllib.parse import urlsplit

APP_VERSION = "1.1.7"
DEFAULT_UPDATE_SOURCE = "88fcfnkh8c-star/hextech-aram-helper"
DEFAULT_UPDATE_REPO_URL = f"https://github.com/{DEFAULT_UPDATE_SOURCE}"
UPDATE_CHECK_MINUTES_RANGE = (5, 1440)
FROZEN = bool(getattr(sys, "frozen", False))
PROJECT_ROOT = Path(__file__).resolve().parents[2]
APP_DIR = Path(sys.executable).resolve().parent if FROZEN else PROJECT_ROOT
BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", APP_DIR)) if FROZEN else PROJECT_ROOT
ASSETS_DIR = APP_DIR / "assets"
if FROZEN and not ASSETS_DIR.is_dir():
    ASSETS_DIR = BUNDLE_DIR / "assets"
DATA_DIR = APP_DIR / "data"
CACHE_DIR = DATA_DIR / "cache"
ICON_CACHE_DIR = DATA_DIR / "icons"
UPDATES_DIR = DATA_DIR / "updates"
PACKAGED_FALLBACK_DIR = BUNDLE_DIR / "data" / "fallback"
if FROZEN and BUNDLE_DIR == APP_DIR and (APP_DIR / "_internal").is_dir():
    PACKAGED_FALLBACK_DIR = APP_DIR / "_internal" / "data" / "fallback"
FALLBACK_DIR = DATA_DIR / "fallback"
if FROZEN and not FALLBACK_DIR.is_dir():
    FALLBACK_DIR = PACKAGED_FALLBACK_DIR
DB_PATH = DATA_DIR / "personal.db"
SETTINGS_PATH = APP_DIR / "settings.json"
LOGS_DIR = APP_DIR / "logs"


def validate_export_path(path: Path, root: Path = APP_DIR) -> Path:
    """保护程序本身及当前数据目录所属的项目，允许用户在根目录保存备份。"""
    path = Path(path)
    protected = {".git", ".venv", "src", "scripts", "tests", "dist", "settings.json",
                 "assets", "_internal", "hextecharamhelper.exe", "logs", "update-manifest.json",
                 "run.py", "start.bat", "readme.md", "pyproject.toml", "requirements.txt", ".gitignore"}
    # 原子替换可能覆盖链接本身，也可能通过父目录链接写入受保护目录。
    for target in {Path(os.path.abspath(path)), path.resolve()}:
        for base in {APP_DIR, BUNDLE_DIR.resolve(), Path(root).resolve()}:
            if not target.is_relative_to(base):
                continue
            parts = tuple(p.rstrip(" .").casefold() for p in target.relative_to(base).parts)
            if (not parts or any(":" in p for p in parts) or parts[0] in protected
                    or (parts[0] == "data" and len(parts) > 1 and (
                        parts[1] in {"fallback", "cache", "icons", "updates"}
                        or parts[1].startswith("personal.db")))):
                raise ValueError("不能覆盖程序、设置、战绩库或数据目录，请另选导出位置")
    return path


# 胜率统计来源 github.com/czgreat/aramhex-data，按 CC BY-NC 4.0 署名，仅限非商用。
ARAMHEX_SOURCE = "https://github.com/czgreat/aramhex-data"
ARAMHEX_LICENSE = "CC BY-NC 4.0"
ARAMHEX_LICENSE_URL = "https://creativecommons.org/licenses/by-nc/4.0/"
ARAMHEX_BASE_URL = "https://raw.githubusercontent.com/czgreat/aramhex-data/main"

# CommunityDragon 会拒绝默认的 urllib 客户端标识。
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    f"(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 HextechAramHelper/{APP_VERSION}"
)

DataMirror = Literal["auto", "github", "jsdelivr", "fastly", "custom"]
Band = Literal["all", "casual", "mid", "high"]
Strategy = Literal["balanced", "highroll"]
CloseAction = Literal["ask", "tray", "exit"]
HudLabelPosition = Literal["inside_bottom", "above", "inside_top", "below"]
HudBackgroundMode = Literal["transparent", "translucent", "solid"]
CornerPosition = Literal["top_right", "top_left"]
HUD_CHOICES = {
    "strategy": get_args(Strategy),
    "hud_label_position": get_args(HudLabelPosition),
    "hud_background_mode": get_args(HudBackgroundMode),
    "corner_position": get_args(CornerPosition),
}
HUD_SWITCHES = ("hud_overlay_enabled", "hud_auto_scan", "corner_trigger_enabled", "dock_to_client")
BANDS: tuple[Band, ...] = ("all", "casual", "mid", "high")
VISIBILITY_SETTINGS = (
    "hide_main_on_game_start", "show_overlay_on_game_start",
    "restore_main_on_game_end",
)
OcrRegion = tuple[float, float, float, float]
# 旧版写入 settings.json 的默认值。只迁移整组三框完全相同的配置。
LEGACY_OCR_REGIONS: tuple[OcrRegion, ...] = (
    (0.19, 0.25, 0.19, 0.50),
    (0.405, 0.25, 0.19, 0.50),
    (0.62, 0.25, 0.19, 0.50),
)
LEGACY_CARD_TITLE_REGIONS: tuple[OcrRegion, ...] = (
    (0.19, 0.40, 0.19, 0.085),
    (0.405, 0.40, 0.19, 0.085),
    (0.62, 0.40, 0.19, 0.085),
)
# 国服 16:9 三选一实测比例，依次为左边距、上边距、宽、高。整卡和标题带独立校准。
DEFAULT_OCR_REGIONS: tuple[OcrRegion, ...] = (
    (0.232, 0.167, 0.166, 0.471),
    (0.417, 0.167, 0.166, 0.471),
    (0.602, 0.167, 0.166, 0.471),
)
DEFAULT_CARD_TITLE_REGIONS: tuple[OcrRegion, ...] = (
    (0.232, 0.355, 0.166, 0.085),
    (0.417, 0.355, 0.166, 0.085),
    (0.602, 0.355, 0.166, 0.085),
)
# 城邦四选一的标准间距。仅供自适应识别使用，设置文件仍保存三框校准值。
DEFAULT_FOUR_CARD_OCR_REGIONS: tuple[OcrRegion, ...] = (
    (0.102, 0.167, 0.166, 0.471),
    (0.312, 0.167, 0.166, 0.471),
    (0.522, 0.167, 0.166, 0.471),
    (0.732, 0.167, 0.166, 0.471),
)
DEFAULT_FOUR_CARD_TITLE_REGIONS: tuple[OcrRegion, ...] = tuple(
    (x, 0.355, w, 0.085) for x, _, w, _ in DEFAULT_FOUR_CARD_OCR_REGIONS
)


_MODS = {"alt": 1, "ctrl": 2, "control": 2, "shift": 4, "win": 8}
_KEYS = {"space": 0x20, "tab": 9, "enter": 13, "esc": 27, "home": 36, "end": 35,
         "insert": 45, "delete": 46, "pageup": 33, "pagedown": 34,
         "left": 37, "up": 38, "right": 39, "down": 40, "backspace": 8}
_KEYS.update({f"f{i}": 0x6F + i for i in range(1, 25)})


def parse_hotkey(text: str) -> tuple[int, int]:
    if not isinstance(text, str) or len(text) > 48:
        raise ValueError("快捷键无效，请输入不超过 48 个字符的组合")
    *modifiers, key = [part.strip().lower() for part in text.split("+")]
    flags = 0
    for part in modifiers:
        flag = _MODS.get(part, 0)
        if not flag or flags & flag:
            raise ValueError(f"快捷键「{text}」有未知或重复的修饰键")
        flags |= flag
    if len(key) == 1 and key.isascii() and key.isalnum():
        return flags, ord(key.upper())
    if key not in _KEYS:
        raise ValueError(f"快捷键「{text}」无效，请使用 F8、Alt+Q 或 Ctrl+Shift+X 等组合")
    return flags, _KEYS[key]


def peek_key_code(name: str) -> int | None:
    """按住查看仅支持单个功能键，空串表示禁用。"""
    key = name.strip().lower() if isinstance(name, str) else ""
    return _KEYS[key] if re.fullmatch(r"f(?:[1-9]|10|11)", key) else None


def _is_ratio(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 1


def is_safe_url(url: object) -> bool:
    """只接收 HTTPS 与本机调试用 HTTP，避免不同解析器对主机或凭据产生歧义。"""
    if not isinstance(url, str) or not url or re.search(r"[\s\\\x00-\x1f\x7f\ud800-\udfff]", url):
        return False
    try:
        parsed = urlsplit(url)
        if (not parsed.hostname or parsed.username is not None or "%" in parsed.netloc
                or parsed.netloc.endswith(":") or parsed.port == 0):
            return False
    except ValueError:
        return False
    return parsed.scheme == "https" or (
        parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost")
    )


def normalize_data_url(value: object) -> str:
    url = value.strip().rstrip("/") if isinstance(value, str) else ""
    return url if is_safe_url(url) and "?" not in url and "#" not in url else ""


def normalize_update_source(value: object) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 2048:
        return ""
    # 与手动检查共用同一个解析器。空配置和离线启动无需初始化下载模块。
    from .updater import UpdateError, resolve_update_endpoint

    source = value.strip()
    try:
        resolve_update_endpoint(source)
    except (ValueError, UpdateError):
        return ""
    return source


def _parse_regions(regions: object, default=DEFAULT_OCR_REGIONS) -> list[OcrRegion]:
    if not isinstance(regions, list) or len(regions) != 3:
        return list(default)
    parsed: list[OcrRegion] = []
    for region in regions:
        if (
            not isinstance(region, (list, tuple))
            or len(region) != 4
            or not all(map(_is_ratio, region))
        ):
            return list(default)
        x, y, width, height = region
        if width <= 0 or height <= 0 or x + width > 1 or y + height > 1:
            return list(default)
        parsed.append((x, y, width, height))
    return parsed


@dataclass(slots=True)
class AppSettings:
    band: Band = "all"
    ocr_hotkey: str = "F8"
    overlay_hotkey: str = "F9"
    overlay_opacity: float = 0.92
    auto_ocr: bool = False
    ocr_regions: list[OcrRegion] = field(default_factory=lambda: list(DEFAULT_OCR_REGIONS))
    demo_mode: bool = False
    auto_sync_data: bool = True
    auto_sync_interval_hours: int = 6
    data_mirror: DataMirror = "auto"
    custom_data_base_url: str = ""
    last_data_sync_at: str = ""
    auto_check_app_update: bool = True
    update_source: str = DEFAULT_UPDATE_SOURCE
    update_source_disabled: bool = False
    app_update_check_minutes: int = 30
    ignored_update_version: str = ""
    hide_hotkey: str = "F10"
    hide_main_on_game_start: bool = True
    show_overlay_on_game_start: bool = False
    restore_main_on_game_end: bool = True
    close_to_tray: bool = True
    close_action: CloseAction = "ask"
    strategy: Strategy = "balanced"
    hud_overlay_enabled: bool = True
    hud_auto_scan: bool = True
    hud_label_position: HudLabelPosition = "inside_bottom"
    hud_background_mode: HudBackgroundMode = "translucent"
    peek_hotkey: str = "F1"
    corner_trigger_enabled: bool = True
    corner_position: CornerPosition = "top_right"
    dock_to_client: bool = True
    card_title_regions: list[OcrRegion] = field(default_factory=lambda: list(DEFAULT_CARD_TITLE_REGIONS))

    def resolve_peek_hotkey(self) -> None:
        # GetAsyncKeyState 也会感知组合键中的 F 键，发生冲突时保留原有全局快捷键。
        vk = peek_key_code(self.peek_hotkey)
        if vk is None or any(parse_hotkey(key)[1] == vk for key in (
                self.ocr_hotkey, self.overlay_hotkey, self.hide_hotkey)):
            self.peek_hotkey = ""

    @classmethod
    def load(cls, path: Path | str = SETTINGS_PATH) -> Self:
        """配置缺失或损坏时使用默认值，单项无效时保留其他有效项。"""
        settings = cls()
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError, RecursionError):
            return settings
        if not isinstance(raw, dict):
            return settings

        if raw.get("band") in BANDS:
            settings.band = raw["band"]
        if _is_ratio(raw.get("overlay_opacity")):
            settings.overlay_opacity = float(raw["overlay_opacity"])
        for key in ("ocr_hotkey", "overlay_hotkey", "hide_hotkey"):
            value = raw.get(key)
            try:
                parse_hotkey(value)
            except ValueError:
                continue
            setattr(settings, key, value.strip())
        # 别名、大小写及修饰键顺序不同也可能是同一组合。
        if parse_hotkey(settings.ocr_hotkey) == parse_hotkey(settings.overlay_hotkey):
            if parse_hotkey(settings.ocr_hotkey) == parse_hotkey("F9"):
                settings.ocr_hotkey = "F8"
            else:
                settings.overlay_hotkey = "F9"
        # 旧版本允许把识别或浮窗改为 F10。保留这两个绑定，给隐藏键分配空闲键。
        used = {parse_hotkey(settings.ocr_hotkey), parse_hotkey(settings.overlay_hotkey)}
        if parse_hotkey(settings.hide_hotkey) in used:
            settings.hide_hotkey = next(k for k in ("F10", "F9", "F8") if parse_hotkey(k) not in used)
        peek = raw.get("peek_hotkey")
        if isinstance(peek, str) and (not peek.strip() or peek_key_code(peek) is not None):
            settings.peek_hotkey = peek.strip().upper()
        settings.resolve_peek_hotkey()
        for key, choices in HUD_CHOICES.items():
            if raw.get(key) in choices:
                setattr(settings, key, raw[key])
        for key in ("auto_ocr", "auto_sync_data", "auto_check_app_update",
                    *HUD_SWITCHES, *VISIBILITY_SETTINGS, "close_to_tray"):
            if isinstance(raw.get(key), bool):
                setattr(settings, key, raw[key])
        # 旧版布尔值只供兼容读取，升级后首次关闭仍询问玩家。
        if raw.get("close_action") in get_args(CloseAction):
            settings.close_action = raw["close_action"]
            settings.close_to_tray = settings.close_action == "tray"
        hours = raw.get("auto_sync_interval_hours")
        if type(hours) is int and 1 <= hours <= 168:
            settings.auto_sync_interval_hours = hours
        if raw.get("data_mirror") in get_args(DataMirror):
            settings.data_mirror = raw["data_mirror"]
        settings.custom_data_base_url = normalize_data_url(raw.get("custom_data_base_url"))
        # v1.0 已允许通过清空发布源关闭联网检查。仅缺少该键时使用预置仓库。
        source = raw.get("update_source", DEFAULT_UPDATE_SOURCE)
        settings.update_source_disabled = (raw.get("update_source_disabled") is True
                                           or isinstance(source, str) and not source.strip())
        settings.update_source = "" if settings.update_source_disabled else normalize_update_source(source)
        minutes = raw.get("app_update_check_minutes")
        low, high = UPDATE_CHECK_MINUTES_RANGE
        if type(minutes) is int and low <= minutes <= high:
            settings.app_update_check_minutes = minutes
        ignored = raw.get("ignored_update_version")
        if (isinstance(ignored, str) and len(ignored) <= 100
                and re.fullmatch(r"[vV]?[0-9]+(?:\.[0-9]+)*(?:[-+a-zA-Z][a-zA-Z0-9.+-]*)?", ignored)):
            settings.ignored_update_version = ignored.lstrip("vV")
        stamp = raw.get("last_data_sync_at")
        if isinstance(stamp, str) and 12 <= len(stamp) <= 64 and stamp.isascii():
            try:
                datetime.fromisoformat(stamp).astimezone()
                settings.last_data_sync_at = stamp
            except (ValueError, OSError, OverflowError):
                pass
        settings.ocr_regions = _parse_regions(raw.get("ocr_regions"))
        settings.card_title_regions = _parse_regions(raw.get("card_title_regions"), DEFAULT_CARD_TITLE_REGIONS)
        if tuple(settings.ocr_regions) == LEGACY_OCR_REGIONS:
            settings.ocr_regions = list(DEFAULT_OCR_REGIONS)
        if tuple(settings.card_title_regions) == LEGACY_CARD_TITLE_REGIONS:
            settings.card_title_regions = list(DEFAULT_CARD_TITLE_REGIONS)
        return settings

    def save(self, path: Path | str = SETTINGS_PATH) -> None:
        """同目录写入临时文件，写完关闭后原子替换，避免意外中断损坏配置。"""
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = NamedTemporaryFile("w", encoding="utf-8", dir=target.parent, delete=False)
        try:
            with temp:
                values = asdict(self)
                values["close_to_tray"] = self.close_action == "tray"
                values["demo_mode"] = False
                # 直接清空发布源后调用 save() 也属于新版显式停用。
                values["update_source_disabled"] = self.update_source_disabled or self.update_source == ""
                json.dump(values, temp, indent=2, ensure_ascii=False, allow_nan=False)
                temp.write("\n")
            Path(temp.name).replace(target)
            self.close_to_tray = values["close_to_tray"]
        finally:
            Path(temp.name).unlink(missing_ok=True)


def load_settings(path: Path | str = SETTINGS_PATH) -> AppSettings:
    return AppSettings.load(path)


def save_settings(settings: AppSettings, path: Path | str = SETTINGS_PATH) -> None:
    settings.save(path)
