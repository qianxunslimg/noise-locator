#!/usr/bin/env bash
# =============================================================================
#  noise-locator · Termux 一键部署与启动脚本
#  适用于 Android 手机（Termux），非 Root 与 Root 手机均可使用。
#
#  功能：
#    1. 安装 Python / numpy / scipy / fastapi / uvicorn 等依赖
#    2. 申请 termux-wake-lock（防止锁屏后 CPU/网络休眠）
#    3. 打印本机局域网 IP
#    4. 在 8765 端口启动服务（0.0.0.0，局域网可访问）
#
#  用法：
#    # 首次使用（在 Termux 中执行）：
#    pkg install git -y
#    git clone <你的仓库地址> && cd noise-locator
#    chmod +x scripts/termux_setup.sh
#    ./scripts/termux_setup.sh            # 安装依赖 + 启动服务
#
#    之后仅需启动服务：
#    ./scripts/termux_setup.sh --serve
#
#  可选参数：
#    --install   安装依赖（默认行为）
#    --serve     仅启动服务
#    --no-lock   不申请 wake-lock
# =============================================================================

set -euo pipefail

# 脚本所在目录 → 仓库根目录
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(dirname "$SCRIPT_DIR")"
SERVER_DIR="$REPO_DIR/server"
PORT="${PORT:-8765}"

# 颜色输出
info()  { printf '\033[1;36m[信息]\033[0m %s\n' "$*"; }
warn()  { printf '\033[1;33m[警告]\033[0m %s\n' "$*"; }
ok()    { printf '\033[1;32m[完成]\033[0m %s\n' "$*"; }
err()   { printf '\033[1;31m[错误]\033[0m %s\n' "$*"; }

INSTALL=1
SERVE=0
USE_LOCK=1
for arg in "$@"; do
  case "$arg" in
    --install) INSTALL=1; SERVE=0 ;;
    --serve)   INSTALL=0; SERVE=1 ;;
    --no-lock) USE_LOCK=0 ;;
    -h|--help)
      sed -n '2,40p' "${BASH_SOURCE[0]}"
      exit 0 ;;
  esac
done

# -----------------------------------------------------------------------------
# 1. 环境检测：确认运行于 Termux
# -----------------------------------------------------------------------------
if [ ! -d /data/data/com.termux ] && ! command -v pkg >/dev/null 2>&1; then
  warn "未检测到 Termux 环境（找不到 pkg 命令）。"
  warn "本脚本面向 Android Termux；若在桌面 Linux 使用，请参考 README 的 PC 启动方式。"
  exit 1
fi

# -----------------------------------------------------------------------------
# 2. 申请 wake-lock（保持后台运行，防止锁屏休眠）
# -----------------------------------------------------------------------------
if [ "$USE_LOCK" = "1" ]; then
  if command -v termux-wake-lock >/dev/null 2>&1; then
    termux-wake-lock
    ok "已申请 wake-lock（屏幕常亮/后台保活）"
    info "如需释放： termux-wake-unlock"
  else
    warn "未安装 termux-api，跳过 wake-lock。"
    warn "可选安装： pkg install termux-api"
  fi
fi

# -----------------------------------------------------------------------------
# 3. 安装系统依赖（python / 编译链 / 数值库）
# -----------------------------------------------------------------------------
if [ "$INSTALL" = "1" ]; then
  info "更新软件源……"
  pkg update -y

  info "安装 Python、编译链与数值库……"
  # python-numpy / python-scipy 为 Termux 预编译包，比 pip 源码编译更快更稳。
  pkg install -y python clang python-pip python-numpy python-scipy

  info "安装 termux-api（提供 wake-lock / 网络信息查询）……"
  pkg install -y termux-api || warn "termux-api 安装失败（不影响服务启动）"

  info "安装 Python Web 依赖（fastapi / uvicorn）……"
  python -m pip install --upgrade pip
  python -m pip install fastapi uvicorn

  ok "依赖安装完成"
fi

# -----------------------------------------------------------------------------
# 4. 打印局域网 IP（方便电脑/其它设备访问）
# -----------------------------------------------------------------------------
info "正在获取本机局域网 IP……"
LAN_IP=""
if command -v termux-wifi-connectioninfo >/dev/null 2>&1; then
  # termux-api 提供的 Wi-Fi 信息
  LAN_IP="$(termux-wifi-connectioninfo 2>/dev/null | grep -oE '"ip"[^,]*' | grep -oE '[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+' | head -n1 || true)"
fi
if [ -z "$LAN_IP" ]; then
  # 兜底：从 ifconfig / ip 输出中提取常见私网地址
  LAN_IP="$( { ifconfig 2>/dev/null || ip -4 addr 2>/dev/null; } \
    | grep -oE '(192\.168|10\.|172\.(1[6-9]|2[0-9]|3[01]))[0-9.]*' \
    | grep -oE '[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+' | head -n1 || true )"
fi
if [ -n "$LAN_IP" ]; then
  info "访问地址： http://${LAN_IP}:${PORT}"
else
  warn "未能自动获取局域网 IP，请手动执行 'ifconfig' 或 'ip addr' 查看 wlan0 地址。"
fi

# -----------------------------------------------------------------------------
# 5. 启动服务
# -----------------------------------------------------------------------------
if [ ! -d "$SERVER_DIR" ]; then
  err "未找到服务目录： $SERVER_DIR"
  exit 1
fi

cd "$SERVER_DIR"

# 首次运行若使用虚拟环境可取消下方注释：
# if [ ! -d .venv ]; then python -m venv .venv; fi
# source .venv/bin/activate

info "启动服务（端口 $PORT，监听 0.0.0.0）……"
info "按 Ctrl+C 停止服务。"
exec python -m uvicorn app:app --host 0.0.0.0 --port "$PORT"

# =============================================================================
#  附录（可选）：Root 手机的 ACC 充电控制，将电量上限限制在 60% 以延长电池寿命
#
#  长时间挂机采集时，保持 100% 满电会加速电池老化。若手机已 Root，可启用
#  Termux 的充电限制：
#
#      # 安装 root 仓库与充电限制工具
#      pkg install root-repo -y
#      pkg install termux-charging-limit -y
#
#      # 限制充电到 60%（到达该电量后停止充电）
#      termux-charging-limit 60
#
#      # 查看当前设置 / 解除限制
#      termux-charging-limit
#      termux-charging-limit -d
#
#  非 Root 手机无法直接控制充电，建议使用带充电保护功能的电源管理 App，
#  或使用支持断电阈值的智能插座。
# =============================================================================
