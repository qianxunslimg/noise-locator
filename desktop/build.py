"""Windows 下运行 python desktop/build.py，单文件产物输出到 build/windows。"""

import argparse
import shutil
import subprocess
import sys
from pathlib import Path


def main():
    desktop = Path(__file__).resolve().parent
    dist = desktop.parent / "build/windows"
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=dist)
    parser.add_argument("--work", type=Path, default=desktop.parent / "build/desktop")
    args = parser.parse_args()
    folder = args.work.resolve()
    # 在 Windows 本地打包，兼容 WSL 共享路径。
    stage = folder / "source"
    stage.mkdir(parents=True, exist_ok=True)
    for name in ("app.py", "view.py", "recorder.py", "settings.py"):
        shutil.copy2(desktop / name, stage / name)
    subprocess.run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            "--onefile",
            "--windowed",
            "--name",
            "NoiseLocator",
            "--workpath",
            str(folder),
            "--specpath",
            str(folder),
            "--distpath",
            str(args.out.resolve()),
            "--hidden-import",
            "serial.tools.list_ports_windows",
            str(stage / "app.py"),
        ],
        check=True,
        cwd=stage,
    )


if __name__ == "__main__":
    main()
