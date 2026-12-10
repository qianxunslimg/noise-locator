# noise-locator · 噪音源定位与四通道波形存证系统

基于 **ESP32-S3-N16R8 + 2×INMP441 数字麦克风 + 2×压电震动传感器** 的噪音源方向定位与四通道同步波形存证系统。通过天花板/地板压电对与上下麦克风对的**到达时间差（TDOA）**以及 **GCC-PHAT 互相关**，判定噪音来源方向（**楼上 / 楼下 / 同层水平**），并留存可回放的波形与音频证据。

数据链路：`ESP32-S3 采集` → `串口/网络上报` → `FastAPI 服务` → `浏览器可视化（零依赖 Web UI）`。

---

## 目录

- [系统架构](#系统架构)
- [硬件清单 BOM](#硬件清单-bom)
- [安全引脚分配表](#安全引脚分配表)
- [接线最佳实践](#接线最佳实践)
- [固件烧录（PlatformIO）](#固件烧录platformio)
- [服务端启动](#服务端启动)
  - [方式一：Termux（安卓手机）](#方式一termux安卓手机)
  - [方式二：桌面 PC / Linux](#方式二桌面-pc--linux)
- [桌面端标定步骤](#桌面端标定步骤)
- [模拟与快速上手](#模拟与快速上手)
- [Web UI 说明](#web-ui-说明)
- [REST API 一览](#rest-api-一览)
- [项目结构](#项目结构)

---

## 系统架构

```
                 ┌─────────────────────────────────────────────┐
                 │  ESP32-S3-N16R8（采集 + 预处理）             │
                 │   · 2×INMP441  I2S 立体声（上/下麦）          │
                 │   · 2×压电震动   ADC 模拟（天花板/地板）      │
                 └───────────────┬─────────────────────────────┘
                                 │ 串口 / WiFi / 数据帧
                                 ▼
                 ┌─────────────────────────────────────────────┐
                 │  FastAPI 服务（server/app.py）               │
                 │   · 事件存储 / 波形切片 / 音频合成           │
                 │   · 到达时间差 + GCC-PHAT 方向判定            │
                 │   · 标定参数（增益 / 间距）                   │
                 └───────────────┬─────────────────────────────┘
                                 │ HTTP :8765
                                 ▼
                 ┌─────────────────────────────────────────────┐
                 │  Web UI（server/static/index.html）          │
                 │   · 事件时间线 / 判定横幅 / 四通道同步波形     │
                 │   · 缩放、拖拽框选、悬停十字准线               │
                 │   · 音频回放 / 通道标定面板                   │
                 └─────────────────────────────────────────────┘
```

---

## 硬件清单 BOM

| 序号 | 物料 | 数量 | 说明 |
| --- | --- | --- | --- |
| 1 | ESP32-S3-**N16R8** 开发板 | 1 | 16MB Flash + 8MB OPI PSRAM；建议 DevKitC-1 形态 |
| 2 | INMP441 I2S 数字麦克风模块 | 2 | 上/下麦对，用于 GCC-PHAT 互相关定位 |
| 3 | 压电震动传感器模块 | 2 | 常见蓝色小板（LM393 比较器 + 模拟输出 AO），或压电陶瓷片 + 前置放大 |
| 4 | 杜邦线 / 排针 / 面包板 | 若干 | 打样与临时连线 |
| 5 | 屏蔽线 / 双绞线 | 若干 | 麦克风与模拟信号走线抗干扰 |
| 6 | 3.3V 电源 / USB | 1 | 传感器统一 3.3V 供电（**严禁 5V 直接供 INMP441**） |
| 7 | 去耦电容（10µF + 100nF） | 各 2 | 电源与 ADC 参考去耦 |

> 说明：压电模块若使用带比较器的「蓝色小板」，取其 **AO（模拟输出）** 接 ESP32 ADC；DO（数字输出）不用。

---

## 安全引脚分配表

> ⚠️ **关键警告**：ESP32-S3-**N16R8** 的 **GPIO33 ~ GPIO37 被 8MB PSRAM 占用**，这些引脚不可作为普通 IO 使用，拉低/误接会导致**启动失败或运行崩溃**。下方引脚分配已完全避开。

| 功能 | ESP32-S3 GPIO | 传感器引脚 | 说明 |
| --- | --- | --- | --- |
| I2S 位时钟（BCLK / SCK） | **GPIO14** | INMP441 `SCK`（两麦并联） | 高速数字信号，走线短 |
| I2S 字选（WS / LRC） | **GPIO15** | INMP441 `WS`（两麦并联） | 左右声道分帧 |
| I2S 数据（DIN / SD） | **GPIO16** | INMP441 `SD`（两麦并联） | 立体声，单数据线接收 |
| 上方麦通道选择 | — | INMP441 #1 `L/R` → **GND** | 左声道 = 上方麦 |
| 下方麦通道选择 | — | INMP441 #2 `L/R` → **3V3** | 右声道 = 下方麦 |
| 天花板压电（模拟） | **GPIO4**（ADC1_CH3） | 压电模块 `AO` | ADC1，与 WiFi 无冲突 |
| 地板压电（模拟） | **GPIO5**（ADC1_CH4） | 压电模块 `AO` | ADC1，与 WiFi 无冲突 |
| 电源 3.3V | `3V3` | INMP441 `VDD`、压电模块 `VCC` | 统一 3.3V |
| 地 | `GND` | INMP441 `GND`、压电模块 `GND` | 单点共地 |

### 需要额外避开的引脚

- **GPIO33 ~ GPIO37**：N16R8 PSRAM 占用，**严禁使用**。
- **GPIO0**：BOOT 按键，低电平进入下载模式。
- **GPIO3**：JTAG 源选择（strapping），上电状态影响启动。
- **GPIO45 / GPIO46**：VDD_SPI 电压选择与 ROM 日志（strapping）。

### 为何压电走 ADC1？

ESP32-S3 的 **ADC2 与 WiFi 射频共用**，WiFi 开启时 ADC2 读数会不可靠。压电模拟采样请固定使用 **ADC1（GPIO1 ~ GPIO10）**。本方案选择 GPIO4 / GPIO5，二者非 strapping、非 PSRAM，安全且稳定。

---

## 接线最佳实践

1. **麦克风 80cm 垂直间距**：两个 INMP441 沿垂直方向布置，间距约 **80cm**（`mic_spacing_mm=800`），顶部为「上方麦」，底部为「下方麦」。间距越精确，GCC-PHAT 时间差换算越准。
2. **I2S 高速信号**：`SCK / WS / SD` 三条 I2S 线尽量**短（建议 <15cm）**并等长走线；可用屏蔽线；避免与压电模拟线、电源线平行长距离捆扎。
3. **压电「蓝色小板」到 ESP32 侧 1.5m 双绞线**：压电模块的模拟输出（AO）与 GND **绞合成双绞线**（约 **1.5m**），再接入 GPIO4/GPIO5 与 GND。双绞可显著抑制工频 50Hz 与空间电磁干扰。
4. **共地**：所有传感器与 ESP32 单点共地，避免接地环路引入噪声。
5. **去耦**：3.3V 电源就近放置 `10µF + 100nF` 电容；压电 ADC 输入端可加 `100nF` 到地滤除高频毛刺。

---

## 固件烧录（PlatformIO）

固件源码位于 `firmware/`。推荐使用 [PlatformIO](https://platformio.org/)（VS Code 插件或命令行 `pio`）。

`platformio.ini` 参考（N16R8 需开启 OPI PSRAM）：

```ini
[env:esp32-s3-devkitc-1]
platform = espressif32
board = esp32-s3-devkitc-1
framework = arduino
monitor_speed = 115200
upload_speed = 921600

; N16R8 = 16MB Flash + 8MB OPI PSRAM，按所用 Arduino 内核开启
board_build.flash_size = 16MB
board_build.psram_type = opi
board_build.arduino.memory_type = qio_opi
```

烧录命令：

```bash
pio run                 # 编译
pio run -t upload       # 上传（必要时按住 BOOT 进入下载模式）
pio device monitor      # 打开串口监视器
```

---

## 服务端启动

### 方式一：Termux（安卓手机）

在手机安装 [Termux](https://termux.dev/)（推荐 F-Droid 版本），可选安装 `Termux:API` 插件用于 wake-lock 与 Wi-Fi 信息查询。

```bash
pkg install git -y
git clone <你的仓库地址> && cd noise-locator
chmod +x scripts/termux_setup.sh

# 安装依赖并启动服务（监听 0.0.0.0:8765）
./scripts/termux_setup.sh

# 之后仅启动服务
./scripts/termux_setup.sh --serve
```

脚本会自动：安装 `python / numpy / scipy / fastapi / uvicorn`，申请 `termux-wake-lock` 防止锁屏休眠，并打印局域网 IP（形如 `http://192.168.x.x:8765`），用同一局域网内的电脑浏览器即可访问。

> 🔋 **Root 手机可选的 ACC 60% 充电限制**：长时间挂机满电会加速电池老化。Root 手机可执行：
> ```bash
> pkg install root-repo -y
> pkg install termux-charging-limit -y
> termux-charging-limit 60   # 充电到 60% 后停止
> ```
> 非 Root 手机无法直接控制充电，建议使用带充电保护的智能插座。

### 方式二：桌面 PC / Linux

```bash
cd noise-locator
python -m venv .venv && source .venv/bin/activate
pip install fastapi uvicorn numpy scipy

cd server
uvicorn app:app --host 0.0.0.0 --port 8765
```

浏览器打开 `http://127.0.0.1:8765` 即可进入 Web UI。

---

## 桌面端标定步骤

标定用于校准各通道增益，并写入麦克风/压电的物理间距，直接影响 TDOA 与方向判定精度。

1. 启动服务并打开 Web UI，点击右上角 **「标定」** 按钮。
2. **静音底噪**：保持环境安静，观察四通道波形底噪与峰值。
3. **压电增益**：分别轻敲天花板、地板，观察「天花板压电峰值」「地板压电峰值」两卡片。调节 `piezo_ceiling_gain` / `piezo_floor_gain`，使两侧对同强度敲击的峰值**大致相等**。
4. **麦克风增益**：说话或轻敲中间位置，观察「上方麦峰值」「下方麦峰值」，调节 `mic_top_gain` / `mic_bottom_gain` 使两者接近。
5. **物理间距**：
   - `mic_spacing_mm = 800`（两麦垂直间距，单位毫米）
   - `piezo_spacing_mm = 2800`（天花板压电与地板压电的垂直距离，单位毫米）
6. 点击 **「保存」**。标定参数将通过 `POST /api/calibration` 持久化。

> 增益值含义与单位以 `server/app.py` 中的缩放逻辑为准；标定时以「峰值接近」为目标反复微调即可。

---

## 模拟与快速上手

未接入硬件时，可通过内置模拟快速体验完整流程。

**方式一：Web UI 按钮** —— 顶部四个按钮：

| 按钮 | 场景（scenario） |
| --- | --- |
| 模拟楼上敲击 | `upstairs_impact` |
| 模拟楼下敲击 | `downstairs_impact` |
| 模拟楼上空气声 | `upstairs_airborne` |
| 模拟隔壁噪音 | `same_floor` |

**方式二：命令行（curl）**：

```bash
# 生成一条模拟事件
curl -X POST http://localhost:8765/api/simulate \
  -H "Content-Type: application/json" \
  -d '{"scenario":"upstairs_impact"}'

# 查看事件列表
curl http://localhost:8765/api/events

# 查看单条事件详情
curl http://localhost:8765/api/events/1

# 下载该事件的立体声 WAV
curl -o event.wav http://localhost:8765/api/events/1/audio.wav
```

生成后，左侧「事件时间线」会出现带颜色徽章的事件，点击即可在主面板查看判定横幅、峰值卡片、音频回放与**四通道同步波形**。

---

## Web UI 说明

- **事件时间线**：颜色徽章标识方向 —— 🔴 楼上、🔵 楼下、🟠 同层/隔壁、⚪ 不确定；附置信度、`Δt` 与删除按钮。
- **判定横幅**：大字展示方向结论 + 置信度 + 判定理由（`reason`）。
- **峰值卡片**：天花板/地板压电峰值、压电能量比 `ΔdB`、麦 GCC-PHAT `Δt`、上下麦峰值等。
- **四通道同步波形**：天花板压电（红）、地板压电（蓝）、上方麦（橙）、下方麦（绿）四轨对齐，共享同一毫秒级 X 轴。
- **缩放**：`全局视图` / `首达波 ±50ms` / `起跳瞬间 ±5ms` / `放大` / `缩小`，支持**鼠标拖拽框选放大**，悬停显示十字准线与四通道精确数值。
- **竖虚线**：白色虚线 = 触发起跳（`onset_ms`）；黄色虚线 = 到达偏移（`onset_ms + piezo_dt_ms`）。
- **标定面板**：读写 `/api/calibration` 的六项参数。

---

## REST API 一览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/events` | 事件列表（含判定、置信度、Δt、峰值、`onset_ms`、`simulated`） |
| GET | `/api/events/{id}` | 单事件详情（含 `analysis`、`onset_ms`、`duration_ms`） |
| GET | `/api/events/{id}/waveform?start_ms=&end_ms=&max_points=1200` | 波形切片（压电两轨 + 麦两轨，各自带 `t_ms`） |
| GET | `/api/events/{id}/audio.wav` | 可回放的立体声 WAV |
| DELETE | `/api/events/{id}` | 删除事件 |
| POST | `/api/simulate` | 模拟事件，body `{"scenario": "..."}` |
| GET / POST | `/api/calibration` | 读取 / 保存标定参数 |

---

## 项目结构

```
noise-locator/
├── firmware/                   # ESP32-S3 固件（采集 + 数据帧上报）
├── server/
│   ├── app.py                  # FastAPI 服务（事件/波形/音频/模拟/标定）
│   └── static/
│       └── index.html          # 零依赖 Web UI（纯 HTML/CSS/JS + Canvas）
├── scripts/
│   └── termux_setup.sh         # Termux 一键部署与启动脚本
├── tests/                      # 自动化测试
└── README.md
```

---

## 许可

本项目用于个人维权取证与噪声源定位教育用途，请遵守当地法律法规采集与使用音频证据。
