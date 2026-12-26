"""无控制台启动时，记录 run.py 导入依赖和初始化桌面端的异常。"""

import runpy
import traceback
from datetime import datetime
from pathlib import Path


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    try:
        runpy.run_path(str(root / "run.py"), run_name="__main__")
    except (Exception, SystemExit) as exc:
        if isinstance(exc, SystemExit) and exc.code in (None, 0):
            raise
        log = root / "logs" / "startup_error.log"
        try:
            log.parent.mkdir(exist_ok=True)
            with log.open("a", encoding="utf-8", errors="backslashreplace") as stream:
                print(f"\n[{datetime.now():%Y-%m-%d %H:%M:%S}] 启动失败", file=stream)
                traceback.print_exc(file=stream)
        except OSError:
            # 项目目录不可写时，pythonw 也没有可用的控制台。
            from ctypes import windll

            windll.user32.MessageBoxW(0, f"{exc}\n无法写入 {log}，请检查目录权限。", "助手启动失败", 0x10)
        raise
