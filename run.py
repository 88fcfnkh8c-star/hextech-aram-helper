"""海克斯大乱斗助手，支持实机、演练和离线数据管理。"""

import argparse
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from hextech_aram.config import AppSettings, load_settings
from hextech_aram.data.repository import DataRepository
from hextech_aram.data.sync_service import SyncError, SyncService


def _restore_cli_output() -> None:
    """无控制台的 Windows 入口也支持命令行、管道及文件重定向。"""
    if os.name != "nt" or sys.stdout is not None:
        return
    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel = ctypes.windll.kernel32
    kernel.GetStdHandle.restype = wintypes.HANDLE
    # STARTF_USESTDHANDLES 提供的重定向句柄会保留；直接运行时接入父控制台。
    kernel.AttachConsole(-1)
    for name, number in (("stdout", -11), ("stderr", -12)):
        handle = kernel.GetStdHandle(number)
        if handle and handle != wintypes.HANDLE(-1).value:
            try:
                fd = msvcrt.open_osfhandle(handle, os.O_WRONLY | os.O_BINARY)
                stream = open(fd, "w", buffering=1, encoding="utf-8", errors="replace")
            except OSError:
                continue
            setattr(sys, name, stream)


def _check_ocr_dependencies() -> None:
    """用内存中的小图走一次标题预处理，不访问玩家屏幕。"""
    import cv2
    import mss
    from PIL import Image
    from hextech_aram.ocr.preprocess import compute_frame_signature

    if os.name == "nt":
        import mss.windows.gdi  # 与实机截图相同的延迟加载后端
    with Image.new("L", (160, 48), 128) as sample:
        if not compute_frame_signature(sample):
            raise RuntimeError("标题预处理失败")
    print(f"mss {mss.__version__}  cv2 {cv2.__version__}  标题预处理通过")


def main(*, single_instance=False) -> int:
    if any(arg in {"--sync-only", "--sync", "--check", "--import", "--export", "--help", "-h"}
           for arg in sys.argv[1:]):
        _restore_cli_output()
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--sync-only", "--sync", dest="sync", action="store_true",
                         help="后台同步并校验数据，完成后退出")
    actions.add_argument("--export", type=Path, metavar="FILE", help="导出已同步的 JSON 包")
    actions.add_argument("--import", type=Path, dest="package", metavar="FILE", help="导入 JSON 包")
    actions.add_argument("--offline", action="store_true", help="仅使用内置离线样本")
    parser.add_argument("--demo", action="store_true", default=None, help="从选人演练开始")
    parser.add_argument("--overlay", action="store_true", help="启动时显示置顶浮窗")
    parser.add_argument("--check", action="store_true", help="打印数据概况并检查截图与图像处理依赖，不打开窗口")
    parser.add_argument("--health-check-file", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--gui-self-test", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()

    if args.gui_self_test:
        if not (single_instance and args.offline and args.health_check_file and not args.check):
            parser.error("离屏自检需使用桌面入口、离线样本和独立的健康标记")
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        args.demo = True
    settings = AppSettings() if args.gui_self_test else load_settings()
    try:
        if args.sync:
            service = SyncService(mirror=settings.data_mirror,
                                  custom_data_base_url=settings.custom_data_base_url)
            with ThreadPoolExecutor(1, thread_name_prefix="hex-sync") as worker:
                result = worker.submit(service.sync, lambda i, n, msg: print(
                    f"[{i}/{n}] {msg}", flush=True)).result()
            settings.last_data_sync_at = result.synced_at
            try:
                settings.save()
            except OSError as exc:
                print(f"同步已完成，未能保存同步时间。{exc}", file=sys.stderr)
        elif args.export:
            print("已导出", SyncService().export_bundle(args.export))
        elif args.package:
            print("已导入", SyncService().import_bundle(args.package))
    except SyncError as exc:
        print(exc, file=sys.stderr)
        return 1

    if args.check or args.sync or args.export or args.package:
        repo = DataRepository(band=settings.band, offline=args.offline)
        if repo.using_fallback and repo.fallback_error:
            print(repo.fallback_error, file=sys.stderr)
        source = "离线样本" if repo.using_fallback else "完整缓存"
        print(f"{source}  {repo.meta.patch} 常规  {len(repo.list_heroes())} 名英雄  "
              f"{len(repo.get_all_augments())} 个海克斯  {len(repo.bundle.items)} 件装备")
        if args.check:
            try:
                _check_ocr_dependencies()
            except Exception as exc:
                print(f"截图或图像处理依赖检查失败。{exc}", file=sys.stderr)
                return 1
        if args.sync or args.package:
            return int(repo.using_fallback)
        return 0

    # 只有桌面入口竞争实例。在加载数据、注册热键和打开个人战绩库之前唤醒旧窗口。
    instance = None
    if single_instance:
        from PySide6.QtWidgets import QApplication
        from hextech_aram.ui.single_instance import SingleInstance

        app = QApplication.instance() or QApplication([])
        if args.gui_self_test:
            import hashlib

            token = hashlib.sha256(os.fsencode(args.health_check_file.resolve())).hexdigest()[:24]
            instance = SingleInstance(f"hextech-verify-{token}")
        else:
            instance = SingleInstance()
        if not instance.start():
            return 0
        app.aboutToQuit.connect(instance.close)
    try:
        from hextech_aram.ui.main_window import run_app
        repo = DataRepository(band=settings.band, offline=args.offline)
        return run_app(repo, demo=args.demo, overlay=args.overlay, instance=instance,
                       health_check_file=args.health_check_file, gui_self_test=args.gui_self_test)
    finally:
        if instance is not None:
            instance.close()


if __name__ == "__main__":
    raise SystemExit(main(single_instance=True))
