"""编译生产采集逻辑，验证 Termux 启动命令和网页脚本。"""

import os
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_firmware_capture_on_host(tmp_path):
    compiler = shutil.which("g++")
    if not compiler:
        pytest.skip("g++ unavailable; run the Compose test service")
    binary = tmp_path / "capture_test"
    subprocess.run([compiler, "-std=c++11", "-Wall", "-Wextra", "-Werror",
                    "-I", str(ROOT / "firmware/include"),
                    str(ROOT / "tests/firmware_capture_test.cpp"), "-o", str(binary)],
                   check=True, timeout=30)
    subprocess.run([str(binary)], check=True, timeout=5)


def test_termux_launches_from_repo_root(tmp_path):
    # 模拟 Termux 的命令入口，执行真实脚本，但不安装包、不启动真实服务。
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in {
        "pkg": "exit 0",
        "python": 'printf "%s\\n" "$PWD" "$@"',
        "termux-wifi-connectioninfo": "exit 1",
        "ifconfig": "exit 1",
        "ip": "exit 1",
    }.items():
        path = bin_dir / name
        path.write_text("#!/bin/sh\n" + body + "\n")
        path.chmod(0o755)
    result = subprocess.run(["bash", str(ROOT / "scripts/termux_setup.sh"), "--serve", "--no-lock"],
                            cwd=tmp_path, env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"},
                            check=True, capture_output=True, text=True, timeout=10)
    assert f"{ROOT}\n-m\nuvicorn\nserver.app:app\n" in result.stdout


def test_browser_script_parses(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("node unavailable; run the Compose test service")
    html = (ROOT / "server/static/index.html").read_text()
    script = tmp_path / "ui.js"
    script.write_text(html.split("<script>", 1)[1].split("</script>", 1)[0])
    subprocess.run([node, "--check", str(script)], check=True, timeout=10)
