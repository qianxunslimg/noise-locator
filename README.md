<div align="center">

# 🔊 noise-locator

**用 ESP32-S3、双压电传感器和双麦克风记录建筑噪声，结合原始波形辅助判断来源方向。**

[![CI](https://github.com/qianxunslimg/noise-locator/actions/workflows/ci.yml/badge.svg)](https://github.com/qianxunslimg/noise-locator/actions/workflows/ci.yml)
[![ESP32-S3](https://img.shields.io/badge/MCU-ESP32--S3--N16R8-E7352C)](#硬件与接线)
[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB)](#电脑端快速体验)
[![Docker Compose](https://img.shields.io/badge/开发-Docker_Compose-2496ED)](docs/development.md)

[快速体验](#电脑端快速体验) · [开发与调试](docs/development.md) · [硬件验收](docs/validation.md) · [协议](docs/protocol.md)

</div>

## 能做什么

- 固件保存触发前 **0.5 秒**、后 **2.5 秒**的四通道原始采样，双麦标称 48kHz、双压电标称每通道 20kHz。
- 后端分析压电起跳时间、能量差和双麦 GCC-PHAT 延迟，输出楼上、楼下、同层方向或不确定。两种证据冲突时返回不确定。
- 网页提供事件分页、四通道波形、±50ms/±5ms 缩放、立体声回放、增益/间距标定和事件 ZIP 导出。
- 无硬件时可生成四类模拟事件，验证从生成、分析、存储到回放的链路。
- 电脑用 Docker Compose 运行、开发和测试；闲置安卓手机使用 Termux 原生运行。

**定位是启发式辅助判断。** 页面上的规则评分不是经过真实房屋数据校准的准确率；两个麦克风不能单独确定具体房间。模拟器使用简化传播模型，真实建筑的安装耦合、反射、多声源和传感器差异需要现场验证。I2S 与 ADC 跨外设对齐为软件估计，不能据此宣称硬件同步或“零丢失”。详见[验收步骤与当前验证边界](docs/validation.md)。

## 电脑端快速体验

需要 Docker Engine/Desktop 和 Compose v2 或更新版本。

```bash
git clone https://github.com/qianxunslimg/noise-locator.git
cd noise-locator
docker compose up -d --build --wait app
```

打开 **http://127.0.0.1:8765**，点击“模拟楼上敲击”等按钮，再查看“起跳瞬间 ±5ms”。数据保存在 `noise-locator_events` 命名卷，普通容器重启或 `docker compose down` 会保留它。

```bash
# 运行 Python、协议、API、固件主机逻辑和脚本回归测试
docker compose run --build --rm test

# 对运行中的服务执行 HTTP 闭环验证；仅清理脚本自己创建的模拟事件
python3 scripts/smoke_test.py

# 查看日志与停止服务
docker compose logs -f app
docker compose down
```

需要 ESP32 或手机接入时，复制 `.env.example` 为 `.env`，将 `NOISE_LOCATOR_BIND` 改为 `0.0.0.0`，再执行 `docker compose up -d app`。设备上报地址填写电脑的局域网 IP。服务目前面向可信局域网，无登录鉴权；不要直接映射到公网。

不使用 Docker 时：

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m pytest -q
python -m uvicorn server.app:app --host 127.0.0.1 --port 8765
```

## 开发与调试

```bash
# 热重载开发服务，独立数据卷，访问 http://127.0.0.1:8766
docker compose up --build dev

# 全部回归测试
docker compose run --rm test
```

运行、开发、测试使用独立数据；后端源码挂载后可直接修改，Python 改动触发重载，HTML 改动刷新浏览器即可。断点调试、单测选择、日志、备份恢复和依赖更新见[开发指南](docs/development.md)。

## 数据流与目录

```mermaid
flowchart LR
    P["天花板 / 地板压电"] --> MCU["ESP32-S3\n非阻塞采集 / 样本窗口 / 溢出恢复"]
    M["上方 / 下方 I2S 麦克风"] --> MCU
    MCU -->|"NL01 + 重试幂等键"| API["FastAPI"]
    SIM["模拟器"] --> API
    API --> DSP["首达波 / GCC-PHAT / 冲突判断"]
    DSP --> DATA["SQLite + NL01 + WAV + 分析快照"]
    DATA --> UI["浏览器波形 / 回放 / 导出"]
```

```text
noise-locator/
├── firmware/                   # PlatformIO 固件，硬件配置和采集状态逻辑
│   ├── include/config.h        # 引脚、采样、触发默认值
│   ├── include/config.local.h.example  # Wi-Fi/服务器地址模板
│   ├── include/capture.h       # 可在主机测试的 ADC 解码和窗口边界
│   └── src/main.cpp            # 采集、触发、重试上传和串口诊断
├── server/                     # HTTP、协议、分析、标定、存储和静态页面
├── tests/                      # 回归测试，使用临时数据目录
├── scripts/                    # Termux 启动、HTTP 闭环验证
├── docs/                       # 开发、协议、硬件验证文档
├── .github/workflows/ci.yml     # 容器测试、HTTP 冒烟、固件交叉编译
├── .vscode/launch.json          # 本地/容器断点调试
├── Dockerfile                  # runtime 和 development 构建目标
├── compose.yaml                # app / dev / test 服务
└── AGENTS.md                   # 个人 Git 身份、禁止 Ligong 等协作规则
```

## 硬件与接线

所需物料：ESP32-S3-N16R8 开发板、两颗 INMP441、两块带 AO 模拟输出的压电模块、面包板/导线和固定胶。模块的模拟输出必须满足 ESP32-S3 ADC 输入范围；先在桌面检查供电、输出和通道方向，再固定到墙面。

| 传感器 | 模块引脚 | ESP32-S3 引脚 | 说明 |
| --- | --- | --- | --- |
| 天花板压电 | VCC / GND / AO | 3V3 / GND / GPIO4 | ADC1_CH3 |
| 地板压电 | VCC / GND / AO | 3V3 / GND / GPIO5 | ADC1_CH4 |
| 上方 INMP441 | VDD / GND / L/R | 3V3 / GND / GND | Left 声道 |
| 下方 INMP441 | VDD / GND / L/R | 3V3 / GND / 3V3 | Right 声道 |
| 两麦共用总线 | SCK / WS / SD | GPIO15 / GPIO16 / GPIO17 | 两麦分别用 L/R 选择时隙 |
| 板载 RGB | — | GPIO48 | 请确认实际开发板的 LED 型号和引脚 |

- N16R8 的八线 PSRAM 使用内部引脚，不将 GPIO33～37 用于本项目外部接线。
- INMP441 接 3.3V，不接 5V；压电使用 ADC1 模拟通道。
- 压电片到放大板的高阻连线保持短；需要延长时延长放大板 AO 到 MCU 的连线，并做好地线、屏蔽与固定。
- 先短线验证 I2S，再逐步延长。长杜邦线的信号质量需要实测。
- 双压电通过 ADC 顺序转换，并非两个 ADC 同时采样；首达波比较需要考虑扫描间隔和模拟前端延迟。

建议安装：压电分别固定到天花板/地板硬表面，两个麦克风沿竖直方向布置，默认间距 800mm；实际距离可通过标定覆盖。压电的粘贴方式和材料应保持一致并记录。

## 固件构建与烧录

```bash
cp firmware/include/config.local.h.example firmware/include/config.local.h
# 编辑 config.local.h：填写个人 Wi-Fi、局域网服务器地址

# 建议使用独立环境，避免 PlatformIO 与 Web 服务依赖冲突
python3 -m venv .venv-pio
source .venv-pio/bin/activate
python -m pip install platformio==6.1.18
pio run --project-dir firmware
pio run --project-dir firmware --target upload
pio device monitor --project-dir firmware
```

PlatformIO 固定 `espressif32@6.9.0`，使用 Arduino 2.0.17 / ESP-IDF 4.4.7，16MB Flash 和 OPI PSRAM 配置。`config.local.h` 已加入忽略规则，勿提交真实 Wi-Fi 密码。

串口 `t` 请求抓拍，`c` 统计 10 秒通道峰值/RMS。触发前需积累历史数据，并受 5 秒冷却约束。日志每分钟输出样本数、DMA 重置数和因缓冲不足丢弃的触发；上传失败最多尝试 5 次，最终失败会打印 `UPLOAD DROPPED`。设备重启会丢失内存中尚未上传的事件。

RGB：绿=空闲、红/蓝=触发传感器侧、黄=上传、紫=上传失败。灯色表示触发状态，最终融合判断以网页为准。

## 安卓 Termux

在支持的 Android 上安装 [F-Droid 版 Termux](https://f-droid.org/packages/com.termux/)，然后：

```bash
pkg install git -y
git clone https://github.com/qianxunslimg/noise-locator.git
cd noise-locator
bash scripts/termux_setup.sh
# 后续启动
bash scripts/termux_setup.sh --serve
```

脚本使用 Termux 提供的 NumPy/SciPy 包和固定的 Web 依赖，从仓库根目录启动服务。不同架构的软件包可用性和 Android 后台限制需要实机确认；关闭电池优化并检查锁屏后的采集。长期插电还需考虑手机温度与电池状态。当前验证记录不包含安卓设备上的 24 小时运行验收。

## 标定、存储与导出

- 网页“标定”设置四通道增益和安装间距；间距留空表示沿用采集包头。局部更新保留其他配置，新事件保存完整标定快照和分析版本。
- 默认存储目录为 `server/data/`；通过 `NOISE_LOCATOR_DATA_DIR` 修改。容器中固定为 `/data`，运行与开发使用不同命名卷。
- 每个事件包含 `event.nl01`、`audio.wav`、`analysis.json`；导出的 ZIP 另含文件 SHA-256 清单 `manifest.json`。
- `NOISE_LOCATOR_MAX_EVENTS=0` 默认保留全部数据；设为正整数时，在新事件保存后删除超出数量的最旧事件。重要记录先导出再启用上限。
- 缩放概览保留极值真实时间点，细节视图返回原始采样；光标读数为相邻点插值，四个通道各自使用幅度刻度。

接口说明可查看运行服务的 `/docs`，二进制字段与兼容规则见 [NL01 协议](docs/protocol.md)。
