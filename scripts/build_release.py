"""在项目虚拟环境中构建、验证并打包 Windows x64 绿色版。"""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import sysconfig
import time
import tomllib
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageOps

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from hextech_aram.config import (
    APP_VERSION, ARAMHEX_LICENSE_URL, ARAMHEX_SOURCE, DEFAULT_UPDATE_REPO_URL,
    DEFAULT_UPDATE_SOURCE, is_safe_url,
)
from hextech_aram.data.snapshot import ALL_FILES
from hextech_aram.updater import MAX_DOWNLOAD_BYTES, verify_local_update_zip
from scripts.package_desktop import build_archive

NAME = "HextechAramHelper"
EXE = f"{NAME}.exe"
ARCHIVE = f"{NAME}-v{APP_VERSION}-win64.zip"
MANIFEST = "update-manifest.json"
DEFAULT_NOTES = (
    f"海克斯大乱斗助手 v{APP_VERSION} 自动扫卡、F8 和截图导入支持普通三卡与城邦四卡，"
    "HUD、浮窗和快搜同步显示全部卡位。修复「快步」等带技能键、技能名或分行标题的识别。"
    "缺少本英雄当前分段样本时，优先显示本英雄全分段参考，其次显示全英雄参考，均不参与评分。"
    "无统计时仍显示神秘卡。手动校准保留三框，恢复默认区域即可自动适配。"
    "HUD 默认贴在卡内空白处，支持 720p 和高缩放。普通海克斯池继续过滤城邦及五杀乐队主题强化。"
    "保留英雄榜单三套出装方案、F1 查看、短暂断线续接和更新脚本就绪检查。"
    "关闭主窗口可选最小化到托盘或直接退出，也可记住选择。"
)
EXCLUDED_MODULES = (
    "pytest", "_pytest", "tkinter", "IPython", "jupyter", "matplotlib", "pandas",
    "scipy", "torch", "tensorflow", "PySide6.QtTest", "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets", "PySide6.QtWebEngineQuick",
)
ASSETS = ROOT / "assets"
ICON = ASSETS / "hextech_icon.ico"
EMBLEM = ASSETS / "hextech_emblem.png"
ICON_SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)
GUIDE = f"""海克斯大乱斗助手 v{APP_VERSION}  ·  Windows x64 绿色便携版

请将整个压缩包解压到有写入权限的目录，保留 _internal 文件夹，双击 {EXE}。
无需安装 Python。请勿直接在压缩包里运行或仅复制 exe。
透明双翼图标可在任务栏和托盘辨认。单实例唤醒会在同一用户会话里恢复原窗口。

极简竖版伴侣窗
• 默认 384 × 630，可切换「对局 / 榜单 / 战绩」。在「设置 → 演练与声明」可
  不开游戏体验选人、三选一和局内场景。点击「切回实机」或重启即可恢复监控。
• 四级游戏发现依次查找运行目录、注册表与安装清单、常用路径、进程命令行。
  「连接诊断」分别显示当前认证来源和候选文件，还可检查游戏窗口、2999 和中文 OCR。
  进入对局后短暂超时会沿用本局英雄，身份未确认时暂停英雄推荐。
• 首次使用内置样本，正常启动后自动同步统计。可在「设置 → 数据与更新」切换
  数据源或导入统计包。图标按需下载，同步后自动刷新。
• 局内没有候选卡时，可查看本英雄优选海克斯 Top 4、稀有度色点和平滑胜率。
  点「敌我 10 人实时战况」展开双方装备与战绩。

三卡直贴 HUD 与城邦四卡模式
• 建议使用无边框窗口。实机进游戏时默认收起主窗口和浮窗。游戏在前台时自动
  识别三卡或四卡标题。三卡按左、中、右标记，四卡从左到右标记为卡1至卡4。
  支持「快步（E）」「静电力场 - 快步」等技能绑定标题，也能识别分行的技能名。
  贴片默认放在卡内空白处，分三行显示建议、胜率和卡名。
  皇冠表示首选，星星表示可选，骰子提醒重随，礼盒表示已识别但暂无统计的神秘卡。
  透明贴片保留雾面底衬，方便在白雪背景上阅读。可在「设置 → 游戏 HUD」预览或调整位置。
  HUD 可点击穿透。助手只读对局信息，请核对名称后自行选择和购买装备。
• 「参考」表示本英雄在所选分段暂无样本。优先看本英雄全分段数据，其次看全英雄
  加权胜率和平均涨幅。参考数据不参与评分和首选判定。内置样本较少，可同步完整统计。

出装、快捷键与窗口设置
• 英雄榜单可对比最多三套出装方案。局内主窗口和浮窗用 ★ 标出智能推荐，
  点击方案可固定本局出装，再点一次恢复自动推荐。悬停可查看装备、胜率、登场率和场次。
• 按住 F1 查看当前方案、胜率、下一件和针对出装，松开收起。也可将鼠标移入游戏
  右上角 48 × 48 的角落热区，移出 1.8 秒后收起。可在设置中切换到左上角。
• F8 手动截屏识别，F9 切换浮窗，F10 隐藏全部或恢复。识别需 Windows
  PowerShell 和系统简体中文 OCR 功能。F8 和截图导入默认自动判断三卡或四卡。
  「设置 → 热键与识别」中的手动校准固定为三框，点「恢复默认区域」可恢复自适应。
• 关闭主窗口时默认询问最小化到托盘或直接退出。勾选「记住我的选择」后，
  可在「设置 → 游戏 HUD → 关闭主窗口时」改回每次询问。托盘模式下后台监控继续运行。
  双击托盘图标切换主窗口，右键可识别、预览 HUD 或选择「退出程序」。
• 个人战绩在 data/personal.db，设置在 settings.json。迁移前请先退出助手并备份
  整个目录。分享时请发送原版 ZIP，避免泄露战绩和个人配置。

程序更新
• 已预设 {DEFAULT_UPDATE_SOURCE}。正常启动约 3 秒后检查新版，默认每 30 分钟复查。
  局内延至对局结束后提醒。点击托盘通知或双击托盘图标，打开主窗口后点击
  「立即更新」。更新后自动重启，保留设置、个人战绩和缓存。
• 在「设置 → 数据与更新」可手动检查、调整间隔（5～1440 分钟）或停用自动检查。
  演练和离线模式会暂停自动检查。清空发布源可关闭联网检查，旧版空值也会保留，
  需要重新启用时点击「恢复默认」。联网更新须通过 SHA-256 和压缩包完整性校验。
• 联网更新不畅时，从可信发布者获取原版 ZIP 和同名 .zip.sha256 文件，放在
  同一目录。点击「本地包更新」直接选择 ZIP，无需解压。校验失败请重新下载。
  未附带校验文件时须再次确认，仅限可信来源。结构残缺的便携包无法安装。
• 更新后等待新版完成初始化。15 秒内未收到健康确认将自动回滚并重启旧版。
  失败时保留备份，事务日志见 data/updates/apply-*/update.log。
  发布页  {DEFAULT_UPDATE_REPO_URL}/releases

非官方社区项目，仅供学习与非商用，未经 Riot Games 认可或赞助。
胜率统计来自 AramHex，离线样本按场次抽样。统计结果不保证本局胜负。
{ARAMHEX_SOURCE}
CC BY-NC 4.0  {ARAMHEX_LICENSE_URL}
静态资料来自 Riot Data Dragon 和 CommunityDragon。
"""


def _fallback_emblem() -> Image.Image:
    """四倍采样绘制金色倒角、对称翼纹和蓝水晶切面，分别缩小到各档 DPI。"""
    image = Image.new("RGBA", (1024, 1024))
    pen = ImageDraw.Draw(image)

    def facet(color, *points):
        pen.polygon([(x * 4, y * 4) for x, y in points], fill=color)

    def hexagon(radius):
        dx, dy = round(radius * .866), radius // 2
        return [(128, 128 - radius), (128 + dx, 128 - dy), (128 + dx, 128 + dy),
                (128, 128 + radius), (128 - dx, 128 + dy), (128 - dx, 128 - dy)]

    facet("#102037", *hexagon(126))
    outer, inner = hexagon(123), hexagon(109)
    for i, color in enumerate(("#f9cb78", "#bc7c39", "#815020", "#dfa04e", "#ffe8ad", "#fff4cd")):
        facet(color, outer[i-1], outer[i], inner[i], inner[i-1])
    facet("#89572c", *inner)
    facet("#ffda90", *hexagon(106))
    mask = Image.new("L", image.size)
    ImageDraw.Draw(mask).polygon([(x*4, y*4) for x, y in hexagon(103)], fill=255)
    halo = ImageOps.colorize(Image.radial_gradient("L"), "#0677ad", "#040c23", whitepoint=158)
    image.paste(halo.resize(image.size), mask=mask)

    for side in (-1, 1):
        for y, length, color in ((81, 36, "#fff0b0"), (109, 23, "#ecc479"), (137, 35, "#cc8939")):
            x = 128 + side * 80
            tail = x - side * length
            facet(color, (x, y), (tail, y + length // 2), (tail, y + length // 2 + 13), (x, y+12))
            facet("#9e5c23", (x, y+12), (tail, y + length // 2 + 13),
                  (tail, y + length // 2 + 17))

    top, left, bottom, right = (128, 41), (76, 115), (128, 215), (180, 115)
    crest, core = (128, 86), (128, 143)
    facet("#091834", (128, 32), (68, 114), (128, 227), (188, 114))
    facet("#a3ffff", top, left, crest)
    facet("#29cdfd", top, crest, right)
    facet("#12a9fd", crest, left, core)
    facet("#0073ce", crest, core, right)
    facet("#0056ae", left, bottom, core)
    facet("#082874", right, core, bottom)
    facet("#efffff", top, (92, 111), left)
    facet("#40edff", left, (92, 111), bottom)
    facet("#0290e3", right, (166, 111), bottom)
    facet("#88ffff", top, (166, 111), right)
    facet("#8afaff", crest, (110, 115), core, (146, 115))
    facet("#ffffff", (128, 97), (122, 115), (128, 131), (134, 115))
    return image


def _brand_image(raw: Path) -> Image.Image:
    if not raw.exists():
        return _fallback_emblem()
    with Image.open(raw) as source:
        rgb = np.asarray(ImageOps.exif_transpose(source).convert("RGB"))
    # 一圈虚拟背景将四边、四角的所有黑色入口连到同一个种子点。
    dark = cv2.inRange(rgb, (0, 0, 0), (18, 18, 18))
    exterior = np.pad(dark, 1, constant_values=255)
    cv2.floodFill(exterior, None, (0, 0), 128, flags=4)
    mask = (exterior[1:-1, 1:-1] != 128).astype(np.uint8) * 255
    # 去掉 JPEG 振铃产生的孤立噪点，但保留与主体分离的翼片。
    _, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    mask[stats[labels, cv2.CC_STAT_AREA] < 5] = 0
    if not mask.any():
        raise ValueError("徽标原图没有可见前景")

    # 羽化带从内侧一像素取样补色，避免黑底参与透明边缘的缩放混色。
    alpha = cv2.GaussianBlur(mask, (5, 5), 1.1)
    interior = cv2.erode(mask, np.ones((3, 3), np.uint8)).astype(np.float32) / 255
    weight = cv2.GaussianBlur(interior, (9, 9), 1.6)
    edge = (alpha > 0) & (interior == 0) & (weight > 0)
    colors = cv2.GaussianBlur(rgb * interior[..., None], (9, 9), 1.6)
    corrected = rgb.copy()
    corrected[edge] = np.clip(colors[edge] / weight[edge, None], 0, 255).astype(np.uint8)
    image = Image.fromarray(np.dstack((corrected, alpha)))
    cropped = image.crop(image.getbbox())
    side = round(max(cropped.size) / 0.92)
    canvas = Image.new("RGBA", (side, side))
    canvas.paste(cropped, ((side - cropped.width) // 2, (side - cropped.height) // 2))
    return canvas


def draw_icon(path: Path, image: Image.Image | None = None) -> None:
    path.parent.mkdir(exist_ok=True, parents=True)
    if image is None:
        image = _brand_image(ASSETS / "hextech_emblem_raw.jpg")
    frames = []
    for size in ICON_SIZES:
        frame = image.resize((size, size), Image.Resampling.LANCZOS)
        if size <= 32:
            alpha = frame.getchannel("A")
            frame = frame.filter(ImageFilter.UnsharpMask(radius=0.7, percent=55, threshold=3))
            frame.putalpha(alpha)
        frames.append(frame)
    frames[-1].save(path, format="ICO", sizes=[frame.size for frame in frames],
                    append_images=frames[:-1])


def prepare_brand_assets(assets_dir: Path = ASSETS) -> None:
    """从同一张原图生成窗口徽标和多分辨率系统图标。"""
    image = _brand_image(assets_dir / "hextech_emblem_raw.jpg")
    draw_icon(assets_dir / ICON.name, image)
    image.resize((256, 256), Image.Resampling.LANCZOS).save(assets_dir / EMBLEM.name)


def freeze(work: Path) -> Path:
    version = tuple(map(int, APP_VERSION.split("."))) + (0,)
    version_file = work / "version.txt"
    version_file.write_text(f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers={version}, prodvers={version}, OS=0x40004, fileType=1),
  kids=[StringFileInfo([StringTable('080404B0', [
    StringStruct('FileDescription', '海克斯大乱斗助手'),
    StringStruct('ProductName', '海克斯大乱斗助手'),
    StringStruct('OriginalFilename', '{EXE}'),
    StringStruct('FileVersion', '{APP_VERSION}'),
    StringStruct('ProductVersion', '{APP_VERSION}')])]),
    VarFileInfo([VarStruct('Translation', [2052, 1200])])])""", encoding="utf-8")
    args = [
        sys.executable, "-m", "PyInstaller", "--onedir", "--windowed", "--noupx",
        "--name", NAME, "--icon", str(ICON), "--paths", str(ROOT / "src"),
        "--specpath", str(work), "--workpath", str(work / "build"),
        "--distpath", str(work / "out"), "--log-level", "WARN",
        "--version-file", str(version_file),
        "--hidden-import", "mss", "--hidden-import", "mss.windows.gdi",
        "--hidden-import", "cv2", "--hidden-import", "hextech_aram.ui.single_instance",
        "--add-data", f"{ICON}:assets", "--add-data", f"{EMBLEM}:assets",
    ]
    for module in EXCLUDED_MODULES:
        args.extend(["--exclude-module", module])
    # 与源码包共用离线样本白名单，避免夹带临时备份、配置或个人记录。
    for name in ALL_FILES:
        src = ROOT / "data" / "fallback" / name
        args.extend(["--add-data", f"{src}:{src.parent.relative_to(ROOT).as_posix()}"])
    subprocess.run([*args, str(ROOT / "run.py")], cwd=ROOT, check=True,
                   env={**os.environ, "PYINSTALLER_CONFIG_DIR": str(work / "cache")})
    app = work / "out" / NAME
    # cv2 的官方钩子会附带视频读写插件。助手只处理内存中的静态截图。
    for plugin in (app / "_internal" / "cv2").glob("opencv_videoio_ffmpeg*_64.dll"):
        if plugin.is_file() and not _contains_link(plugin):
            plugin.unlink()
    (app / "使用说明.txt").write_text(GUIDE, encoding="utf-8")
    return app


def verify_exe(app: Path) -> None:
    for flags in (["--check"], ["--offline", "--check"]):
        result = subprocess.run([app / EXE, *flags], cwd=app, timeout=60, capture_output=True,
                                encoding="utf-8", errors="replace")
        sources = ("离线样本",) if "--offline" in flags else ("离线样本", "完整缓存")
        if (result.returncode or not result.stdout.startswith(sources)
                or not all(s in result.stdout for s in ("英雄", "海克斯", "装备", "mss ", "cv2 ", "标题预处理通过"))):
            raise RuntimeError(f"运行 {' '.join(flags)} 失败（退出码 {result.returncode}）"
                               f"\n{result.stdout}\n{result.stderr}")
        print(" ".join(flags), result.stdout.strip())
    for asset in (ICON, EMBLEM):
        if (app / "_internal" / "assets" / asset.name).read_bytes() != asset.read_bytes():
            raise RuntimeError(f"内置图标与本次构建资源不符。{asset.name}")
    _verify_gui([app / EXE], app)


def _verify_gui(command: list, app: Path) -> None:
    """启动两个独立进程，复用正式 GUI、健康标记和管道，隔离个人数据及热键。"""
    with TemporaryDirectory(prefix="助手 自检-", dir=app.parent) as folder:
        marker = Path(folder) / "health.ok"
        args = [*command, "--offline", "--gui-self-test", "--health-check-file", marker]
        env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
        with subprocess.Popen(args, cwd=app, env=env) as first:
            try:
                deadline = time.monotonic() + 30
                while not marker.is_file() or marker.read_bytes() != b"OK":
                    if first.poll() is not None or time.monotonic() >= deadline:
                        raise RuntimeError(f"离屏 GUI 启动未通过健康检查，退出码 {first.returncode}")
                    time.sleep(.05)
                subprocess.run(args, cwd=app, env=env, check=True, timeout=20)
                if first.wait(timeout=10) != 0:
                    raise RuntimeError("主实例未能恢复隐藏的离屏窗口")
            finally:
                if first.poll() is None:
                    first.kill()
                    first.wait()
    print("离屏 GUI、双翼图标、健康标记、双进程单实例唤醒及 OK 应答通过")


def package(app: Path, download_url: str = "", notes: str = DEFAULT_NOTES, *,
            repo: str = DEFAULT_UPDATE_SOURCE) -> None:
    if {path.name for path in app.iterdir()} != {EXE, "_internal", "使用说明.txt"}:
        raise ValueError("绿色版根目录内容异常，已停止打包以免夹带个人数据")
    archive = app.parent / ARCHIVE
    with ZipFile(archive, "w", compression=ZIP_DEFLATED) as bundle:
        for path in sorted(app.rglob("*")):
            if path.is_symlink() or path.is_junction():
                raise ValueError(f"打包目录包含链接，已停止打包。{path}")
            if path.is_file():
                bundle.write(path, path.relative_to(app.parent).as_posix())
    if archive.stat().st_size > MAX_DOWNLOAD_BYTES:
        raise ValueError("生成的 ZIP 超过程序更新器下载上限，请检查打包内容")
    with archive.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    archive.with_suffix(".zip.sha256").write_text(f"{digest}  {ARCHIVE}\n", encoding="utf-8")
    # 使用实际更新器校验即将发给用户的 ZIP 和校验文件，避免发布无法安装的包。
    verify_local_update_zip(archive)
    releases = f"https://github.com/{repo}/releases"
    manifest = {
        "version": APP_VERSION, "notes": notes, "sha256": digest, "size_bytes": archive.stat().st_size,
        "download_url": download_url or f"{releases}/download/v{APP_VERSION}/{ARCHIVE}",
        "html_url": f"{releases}/tag/v{APP_VERSION}",
    }
    (app.parent / MANIFEST).write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")


def _contains_link(path: Path) -> bool:
    return any(p.is_symlink() or p.is_junction() for p in (*reversed(path.parents), path))


def publish(output: Path, dist: Path) -> None:
    """只发布本次构建的文件，保留旧目录里运行时产生的数据以及其他分发包。"""
    # 先替换主程序，若仍在运行就提前失败。全部文件就绪后再发布清单。
    paths = [Path(NAME, EXE), Path(NAME, "使用说明.txt")]
    paths.extend(src.relative_to(output) for src in (output / NAME / "_internal").rglob("*")
                 if src.is_file())
    paths.extend(map(Path, (ARCHIVE, f"{ARCHIVE}.sha256", MANIFEST)))
    files = [(output / path, dist / path) for path in paths]
    # 两份清单均在构建临时目录中准备好，最后原子替换，避免发布半写入的 JSON。
    root_copy = output / "root-manifest.json"
    files.append((root_copy, dist.parent / MANIFEST))
    for _, dest in files:
        if _contains_link(dest) or dest.is_dir():
            raise ValueError(f"发布目标存在链接或同名目录，请先检查 {dest}")
    with root_copy.open("xb") as copy:
        copy.write((output / MANIFEST).read_bytes())
    for src, dest in files:
        dest.parent.mkdir(exist_ok=True, parents=True)
        src.replace(dest)


def verify_distribution(dist: Path) -> None:
    """核对最终 ZIP、校验文件、更新清单和发布目录中的关键文件。"""
    archive = dist / ARCHIVE
    raw = (dist / MANIFEST).read_bytes()
    if (dist.parent / MANIFEST).read_bytes() != raw:
        raise ValueError("项目根目录和 dist 的更新清单不一致")
    manifest = json.loads(raw.decode("utf-8"))
    with archive.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    checksum = archive.with_suffix(".zip.sha256").read_text(encoding="utf-8")
    if (checksum != f"{digest}  {ARCHIVE}\n" or manifest["sha256"] != digest
            or manifest["size_bytes"] != archive.stat().st_size or manifest["version"] != APP_VERSION):
        raise ValueError("发布包与校验文件或更新清单不一致")
    with ZipFile(archive) as bundle:
        for filename in (EXE, "使用说明.txt", f"_internal/assets/{ICON.name}", f"_internal/assets/{EMBLEM.name}"):
            if bundle.read(f"{NAME}/{filename}") != (dist / NAME / filename).read_bytes():
                raise ValueError(f"发布包内容不一致。{filename}")
    print(f"SHA-256  {digest}")


def remove_previous_archive(dist: Path) -> None:
    """仅清理校验文件与内容匹配的旧版发布包，原有解压目录中可能含有用户数据。"""
    if _contains_link(dist):
        return
    for archive in dist.glob(f"{NAME}-v*-win64.zip"):
        match = re.fullmatch(rf"{NAME}-v([0-9]+\.[0-9]+\.[0-9]+)-win64\.zip", archive.name)
        if not match or match[1] == APP_VERSION:
            continue
        checksum = archive.with_suffix(".zip.sha256")
        if not all(not _contains_link(p) and p.is_file() for p in (archive, checksum)):
            continue
        with archive.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if checksum.read_text(encoding="utf-8", errors="replace").split() == [digest, archive.name]:
            archive.unlink()
            checksum.unlink()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=DEFAULT_UPDATE_SOURCE, help="发布仓库，格式为 owner/repo")
    parser.add_argument("--download-url", default="", help="自托管 ZIP 地址，留空时使用 GitHub Release")
    parser.add_argument("--notes", default=DEFAULT_NOTES, help="更新说明")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-zA-Z0-9_-]+/[a-zA-Z0-9_-][a-zA-Z0-9._-]*", args.repo):
        parser.error("请使用 owner/repo 格式的 GitHub 仓库名")
    if args.download_url and not is_safe_url(args.download_url):
        parser.error("请使用 HTTPS 下载地址，或使用本机 HTTP 地址进行测试")
    if sysconfig.get_platform() != "win-amd64":
        parser.error("请使用 Windows x64 Python 打包")
    if tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"] != APP_VERSION:
        parser.error("请先统一 pyproject.toml 和 config.py 的版本号")
    prepare_brand_assets()
    dist = ROOT / "dist"
    if _contains_link(dist):
        parser.error("发布目录不能位于链接中")
    dist.mkdir(exist_ok=True)
    # 从空目录构建，禁止 PyInstaller 自动清空用户可能已实际运行过的 dist 目录。
    with TemporaryDirectory(prefix=".release-", dir=dist) as stage:
        app = freeze(Path(stage))
        verify_exe(app)
        package(app, args.download_url, args.notes, repo=args.repo)
        publish(app.parent, dist)
    verify_distribution(dist)
    source = dist / "hextech-aram-helper.zip"
    build_archive(source)
    remove_previous_archive(dist)
    print(f"已生成 {dist / ARCHIVE}、校验文件、更新清单及 {source}，并同步到 {ROOT / MANIFEST}")


if __name__ == "__main__":
    main()
