<div align="center">

# 🔊 noise-locator

**用 50 块钱硬件 + 一台闲置安卓手机，把「到底是楼上还是楼下在吵」变成毫秒级四通道波形铁证**

[![ESP32-S3](https://img.shields.io/badge/MCU-ESP32--S3--N16R8-E7352C?logo=espressif&logoColor=white)](#-硬件清单与安全接线)
[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/Backend-FastAPI-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![DSP](https://img.shields.io/badge/DSP-GCC--PHAT_%2B_TDOA-6B4FBB)](#-双引擎定位原理)
[![Web UI](https://img.shields.io/badge/Web_UI-Zero_Dependency_Canvas-F59E0B)](#-四通道波形可视化)
[![Tests](https://img.shields.io/badge/pytest-39_passed-10B981)](#-快速体验免硬件-30-秒跑通)

[为什么做这个](#-为什么需要-noise-locator) •
[双引擎原理](#-双引擎定位原理) •
[架构与时序](#-系统架构与工作流) •
[硬件与安全接线](#-硬件清单与安全接线) •
[30 秒免硬件体验](#-快速体验免硬件-30-秒跑通) •
[固件烧录与手机部署](#-固件烧录与手机部署) •
[桌面校准](#-正式上墙前-10-秒校准)

</div>

---

## 💡 为什么需要 noise-locator？

半夜天花板传来“咚咚咚”，物业说“没证据”，楼上说“不是我家”，楼下说“我也听见了”——在钢筋混凝土建筑里，**靠人耳和普通分贝仪根本分不清噪音来自楼上、楼下还是隔壁**。

| 痛点 | 人耳盲猜 / 普通分贝仪 / 手机录像 | 🔊 noise-locator 方案 |
| :--- | :--- | :--- |
| **结构传声分不清上下** | 混凝土剪力墙四处反射，楼下敲顶听着也像楼上踩地板 | **双压电片紧贴天花板 + 地板**（20 kHz 同步采样），直接对比**峰值能量差（dB）+ 首达波起跳先后** |
| **空气声没有方向感** | 手机单麦只能录个响，证明不了声音从哪来 | **双 INMP441 共用同一 I2S 总线**（48 kHz 硬件零漂移同步），跑 **GCC-PHAT 互相关**算精确延迟 `Δt` 与仰角 |
| **撞击太快漏抓开头** | 响了之后才手动开录，最关键的前 2 毫秒“首达波”早没了 | **ESP32-S3 8MB PSRAM 预触发环形缓存**：死死锁住**响声前 0.5s + 后 2.5s**完整四通道原始波形 |
| **回声混在一起看不懂** | 普通波形图缩成一团，5ms 后全是房间混响 | **零依赖毫秒级同步缩放网页**：一键放大到 **`±5ms` 起跳瞬间**，肉眼一眼看清谁先动、谁峰值高 |
| **24h 挂机成本高** | 买专业声学阵列动辄几千块 | **整套硬件 ~¥50** + 闲置安卓手机（**非 Root / Root 通用**，Termux 离线跑），主力机浏览器随时回放取证 |

---

## 🎯 双引擎定位原理

建筑噪音分两类，单一传感器极易误判，本系统采用**固体震动 + 空气声波双引擎交叉印证**：

| 引擎 | 传感器布置 | 采样率 | 物理依据 | 怎么判别楼上 / 楼下 |
| :--- | :--- | :--- | :--- | :--- |
| **🧱 结构震动引擎** | 压电片 #1 贴**天花板**<br>压电片 #2 贴**地板** | `20 kHz × 2`<br>(0.05 ms/点) | 混凝土声速 ~3500 m/s，跨层经承重墙衰减 **10~20 dB** | 天花板峰值远高于地板且先起跳 (`Δt > 0`) → **楼上**；反之 → **楼下** |
| **🎙️ 空气声学引擎** | INMP441 #1 挂**上方**<br>INMP441 #2 挂**下方**<br>竖直间距 **80 cm** | `48 kHz × 2`<br>(0.02 ms/点) | 空气声速 343 m/s，80 cm 最大延迟 **2.33 ms（~112 采样点）** | GCC-PHAT 峰值延迟 `Δt > 0` → **楼上**；`Δt < 0` → **楼下**；`Δt ≈ 0` → **同层隔壁** |

> [!TIP]
> **看波形的黄金法则**：只盯起跳最前面 **2 ~ 5 毫秒**的“首达波”！5 毫秒之后墙壁/顶底的混响反射全部叠在一起，而最开头那几毫秒一定是直达波——**谁先起跳、谁振幅大，真相就在这 5 毫秒里。**

---

## 🧭 系统架构与工作流

### 总体数据流

```mermaid
flowchart LR
    subgraph SENSORS["📡 墙面四通道传感器阵列"]
        P1["🔴 天花板压电 (AO)"]
        M1["🟠 上方 INMP441 (L)"]
        M2["🟢 下方 INMP441 (R)"]
        P2["🔵 地板压电 (AO)"]
    end

    subgraph MCU["⚡ ESP32-S3-N16R8 (放墙中段)"]
        CAP["Core 1 · 确定性采集<br/>I2S 48kHz + ADC1 20kHz"]
        RING["8MB PSRAM 预触发环缓<br/>锁定 前0.5s + 后2.5s"]
        LED["🌈 板载 RGB 指示灯<br/>红=楼上 · 蓝=楼下 · 绿=待机"]
        NET["Core 0 · Wi-Fi 上报<br/>NL01 二进制帧 POST"]
    end

    subgraph PHONE["📱 闲置安卓手机 (Termux) / PC"]
        API["FastAPI 服务端 (:8765)<br/>SQLite + WAV + 原始波形归档"]
        DSP["DSP 双引擎定位<br/>压电峰值比 + GCC-PHAT"]
        UI["📊 零依赖四通道波形网页<br/>±5ms 缩放 · 十字光标 · 音频回放"]
    end

    P1 --> CAP
    P2 --> CAP
    M1 --> CAP
    M2 --> CAP
    CAP --> RING --> NET
    CAP --> LED
    NET -->|"HTTP POST /api/events/ingest"| API
    API --> DSP --> UI
```

### 预触发抓拍时序（为什么绝不漏抓首达波）

```mermaid
sequenceDiagram
    participant Env as 💥 邻居敲击/脚步
    participant S3 as ⚡ ESP32-S3 (8MB PSRAM)
    participant Srv as 🧠 手机 Termux / FastAPI
    participant Web as 📊 主力机浏览器

    Note over S3: 平时静默滚动写入 PSRAM 环形缓存（零网络流量）
    Env->>S3: 突然响起“咚”一声（超过动态底噪阈值）
    S3->>S3: 立即锁定前 500ms + 继续录后 2500ms（4通道零丢失）
    S3->>Srv: POST /api/events/ingest (48字节 NL01 头 + 原始 PCM)
    Srv->>Srv: 去直流 + 压电 dB/首达波 + 双麦 GCC-PHAT + 存 stereo WAV
    Web->>Srv: 打开局域网网页，点「起跳瞬间 ±5ms」
    Srv-->>Web: 返回四通道对齐波形 + 判定结论 + 原始录音
```

---

## ✨ 核心特性

- 🧠 **8MB PSRAM 预触发抓拍**：充分利用 ESP32-S3-N16R8 大内存，永远留住撞击发生前的 500ms 静音基准与最关键的毫秒级起跳沿。
- 🎚️ **硬件级同步双麦**：两颗 INMP441 共用 `SCK/WS/SD`，靠 `L/R` 区分左右声道，彻底消除多设备时钟漂移。
- 🌈 **板载 RGB 实时方向灯**：ESP32-S3 自带 WS2812（`GPIO48`），听见响声瞄一眼灯色即知触发侧（红=天花板/上方，蓝=地板/下方，黄=上传中，绿=正常待机）。
- 📈 **零依赖离线四通道波形器**：纯 HTML5 Canvas 实现，无任何外部 CDN，手机/电脑局域网秒开；支持 `全局视图 / ±50ms / ±5ms` 一键缩放、鼠标/手指拖拽框选、悬停十字光标同步读出四通道精确数值。
- 🧪 **免硬件物理级模拟器**：内置 4 种真实物理场景生成器（含混凝土 3500m/s 延迟、空气 343m/s 延迟、跨层衰减、房间混响与底噪），硬件在途时就能完整体验与调参。
- 📱 **Root / 非 Root 手机通吃**：走 Wi-Fi 通信，普通旧安卓机装 Termux 即可运行；若有 Root 手机可配合 ACC 锁电 60% 实现长期安全挂机。

---

## 🔩 硬件清单与安全接线

### 硬件 BOM（总成本约 ¥50）

| 物料 | 数量 | 关键说明 |
| :--- | :---: | :--- |
| **ESP32-S3-N16R8 开发板** | 1 | 16MB Flash + 8MB OPI PSRAM（建议已焊排针版） |
| **INMP441 I2S 数字麦克风** | 2 | 若买到无焊排针版需自备电烙铁焊接 |
| **压电震动敲击传感器模块** | 2 | 陶瓷压电片 + 蓝色放大/比较小板，取 **`AO` 模拟口** |
| **400 孔面包板 + 公对母/母对母杜邦线** | 1 套 | 方便两颗 INMP441 并联共用 `SCK/WS/SD/3V3/GND` |
| **延长线（1.5m × 2）** | 2 根 | 剪家里**废旧网线**（双绞线抗干扰最强）或买 3P 1.5m 杜邦延长线 |
| **蓝丁胶 (Blu-Tack) / 纳米无痕胶** | 若干 | 将压电片紧紧压贴在硬水泥顶 / 瓷砖地板上 |

### ESP32-S3-N16R8 专属安全引脚表

> [!CAUTION]
> 1. **严禁使用 `GPIO33 ~ GPIO37`**：N16R8 的 8MB 八线 PSRAM 内部占用这 5 个引脚，误接会直接崩溃重启！
> 2. **INMP441 严禁接 5V**：所有传感器统一接 **`3V3`**，否则必烧麦且可能损坏 ADC 口。
> 3. **压电必须走 ADC1（GPIO1~10）**：ESP32-S3 的 ADC2 与 Wi-Fi 冲突，本固件固定使用 `GPIO4` / `GPIO5`。

| 传感器 | 模块引脚 | 接 ESP32-S3 引脚 | 备注（与 `firmware/include/config.h` 完全一致） |
| :--- | :--- | :--- | :--- |
| **天花板压电模块** | `VCC` / `GND` / `AO` | `3V3` / `GND` / **`GPIO4`** | `ADC1_CH3` |
| **地板压电模块** | `VCC` / `GND` / `AO` | `3V3` / `GND` / **`GPIO5`** | `ADC1_CH4` |
| **上方 INMP441（左声道）** | `VDD` / `GND` / `L/R` | `3V3` / `GND` / **`GND`** | `L/R` 接地 = Left（上方麦） |
| **下方 INMP441（右声道）** | `VDD` / `GND` / `L/R` | `3V3` / `GND` / **`3V3`** | `L/R` 接 3.3V = Right（下方麦） |
| **两颗 INMP441 共用总线** | `SCK` / `WS` / `SD` | **`GPIO15`** / **`GPIO16`** / **`GPIO17`** | 面包板一分二并联，线长各 ≤ 40cm |
| **板载状态 RGB 灯** | — | **`GPIO48`** | 开发板内置 WS2812，无需外接 |

### 墙面布线黄金避坑（省下几小时排查 50Hz 杂波）

```text
  [天花板硬水泥面] ── 紧贴 ── [黑色压电片] ═短线═ [蓝色小板] ════ 1.5m 双绞线(网线) ════╗
                                                                                     ║
  [墙中上部 +40cm] ────────── [INMP441 上麦 (L/R→GND)] ──── 40cm 杜邦线 ────┐         ║
                                                                           ▼         ▼
  [墙面中段 1.4m]                                                    ┌───────────────────┐
                                                                     │  ESP32-S3-N16R8   │
                                                                     └───────────────────┘
  [墙中下部 -40cm] ────────── [INMP441 下麦 (L/R→3V3)] ──── 40cm 杜邦线 ────┘         ▲
                                                                                     ║
  [硬瓷砖地板面]   ── 紧贴 ── [黑色压电片] ═短线═ [蓝色小板] ════ 1.5m 双绞线(网线) ════╝
```

> [!WARNING]
> **延长线一定要接在 `[蓝色小板] ↔ [ESP32]` 这一段！**
> 千万不要剪断延长 `[黑色压电片] ↔ [蓝色小板]` 那两根细线——压电片原始信号阻抗极高，拉长 1.5 米会变成一根收音机天线，波形里全是 50Hz 电网正弦波！

---

## 🚀 快速体验（免硬件 30 秒跑通）

快递还没到？现在就能在电脑或手机上直接启动服务，用物理模拟器体验四通道毫秒级波形定位：

```bash
git clone git@github.com:qianxunslimg/noise-locator.git
cd noise-locator
pip install -r server/requirements.txt

# 1. 跑一遍 39 项单元测试（协议 / GCC-PHAT 亚采样点精度 / 四场景分类 / API）
pytest -v

# 2. 启动服务端
uvicorn server.app:app --host 0.0.0.0 --port 8765
```

打开浏览器访问 **`http://127.0.0.1:8765`**，依次点击顶部按钮：
- `模拟楼上敲击` / `模拟楼下敲击` / `模拟楼上空气声` / `模拟隔壁噪音`
- 点击波形工具栏的 **`起跳瞬间 ±5ms`**，即可直观看到四通道谁先起跳、峰值差多少 dB，并播放立体声录音！

---

## 🔧 固件烧录与手机部署

### 1. 烧录 ESP32-S3-N16R8 固件（PlatformIO）

编辑 [`firmware/include/config.h`](firmware/include/config.h)，填入你的 Wi-Fi 与手机/电脑局域网 IP：

```c
#define WIFI_SSID          "你的WiFi名"
#define WIFI_PASSWORD      "你的WiFi密码"
#define SERVER_INGEST_URL  "http://192.168.1.100:8765/api/events/ingest"
```

使用 VS Code + PlatformIO 插件或命令行一键编译烧录：

```bash
cd firmware
pio run -t upload && pio device monitor
```

### 2. 安卓手机 Termux 24h 部署（非 Root / Root 通用）

在闲置安卓手机上安装 [F-Droid 版 Termux](https://f-droid.org/packages/com.termux/)，克隆本仓库后一键启动：

```bash
git clone https://github.com/qianxunslimg/noise-locator.git
cd noise-locator
bash scripts/termux_setup.sh
```

> [!NOTE]
> - **非 Root 手机**：在系统电池设置中将 Termux 设为「无限制」并在多任务界面锁后台，脚本会自动申请 `termux-wake-lock`。
> - **Root 手机（Magisk / KernelSU）**：推荐搭配 **ACC (Advanced Charging Controller)** 将电量上限锁在 `50% ~ 60%`，长期插电挂机不伤电池不鼓包。

---

## 📏 正式上墙前 10 秒校准

不同批次压电片存在 10%~20% 的出厂灵敏度差异，正式粘上天花板/地板前建议做一次快速校准：

1. **先在书桌上测试**：用 30cm/40cm 杜邦线把两块压电片压在书桌左右两端，分别敲左/右两侧，确认波形方向和峰值反应正确。
2. **串口基准校准**：串口监视器输入 `c` 回车（进入 10 秒基准统计模式），在两颗传感器**正中间**均匀拍手或轻敲 3~5 次，观察四通道峰值比例。
3. **填入标定系数**：打开网页右上角 **`标定`**，填入增益微调与实际测量间距（`mic_spacing_mm` / `piezo_spacing_mm`），系统会自动持久化并作用于后续所有事件。
4. **手动抓拍测试**：串口输入 `t` 回车可随时强制触发一次抓拍并推送到手机验证链路。

---

## 📊 四通道波形可视化与 API

### 零依赖 Web UI（`server/static/index.html`）
- **四通道对齐时间轴**：`天花板压电（红）` / `地板压电（蓝）` / `上方麦（橙）` / `下方麦（绿）`
- **交互缩放**：`全局视图`、`首达波 ±50ms`、`起跳瞬间 ±5ms`、鼠标/手指拖拽框选放大、悬停十字光标同步读数
- **证据留存**：每次事件自动归档至 `server/data/events/<id>/`（含原始 `event.nl01`、48kHz 立体声 `audio.wav` 与 `analysis.json`）

<details>
<summary>📡 展开查看 REST API 与 NL01 二进制协议说明</summary>

#### REST API
| 方法 | 路径 | 说明 |
| :--- | :--- | :--- |
| `POST` | `/api/events/ingest` | 接收 ESP32-S3 上报的 `NL01` 原始二进制包（`application/octet-stream`） |
| `GET` | `/api/events` | 获取历史事件时间线（含判定结论、置信度、峰值、能量比、`Δt`） |
| `GET` | `/api/events/{id}` | 获取单条事件详情与默认概览/缩放波形 |
| `GET` | `/api/events/{id}/waveform?start_ms=-5&end_ms=5&max_points=1200` | 按任意毫秒窗口动态拉取四通道对齐波形（缩放小时返回原始精确采样点） |
| `GET` | `/api/events/{id}/audio.wav` | 在线播放或下载 48kHz 16-bit 立体声原始录音 |
| `POST` | `/api/simulate` | 生成模拟事件（`upstairs_impact` / `downstairs_impact` / `upstairs_airborne` / `same_floor`） |
| `GET / POST` | `/api/calibration` | 读取或更新四通道标定增益与传感器间距 |

#### `NL01` 二进制协议（小端序 48 字节包头）
Python 解析格式：`struct.Struct('<4sHHQIIIIIHHB7s')`，与 C 端 `firmware/include/protocol.h` 的 `NL01Header` 逐字节对齐：
- 48 字节包头（魔数 `NL01`、版本、标志位、UTC 毫秒时间戳、麦/压电采样率与帧数、预触发毫秒数、传感器间距、触发源）
- 紧随 `mic_samples × 2` 个 `int16` 交错立体声 `[top, bottom]`
- 紧随 `piezo_samples × 2` 个 `int16` 交错双压电 `[ceiling, floor]`

</details>

---

## 📁 项目结构

```text
noise-locator/
├── firmware/                   # ESP32-S3-N16R8 PlatformIO 固件
│   ├── platformio.ini          # 16MB Flash + 8MB OPI PSRAM 配置
│   ├── include/
│   │   ├── config.h            # 安全引脚表、Wi-Fi、采样率与触发阈值
│   │   └── protocol.h          # 48 字节 NL01 二进制协议头
│   └── src/main.cpp            # 双核采集 + PSRAM 预触发环缓 + RGB 灯 + HTTP 上报
├── server/                     # FastAPI 后端与 DSP 定位引擎
│   ├── protocol.py             # NL01 编解码与校验
│   ├── analyzer.py             # 压电首达波/dB + 双麦 GCC-PHAT + 融合判定 + 波形切片
│   ├── storage.py              # SQLite 元数据 + WAV/原始波形归档 + 标定持久化
│   ├── simulator.py            # 四场景物理级噪音模拟器
│   ├── app.py                  # FastAPI 接口与静态页面托管
│   └── static/index.html       # 零依赖离线 Canvas 四通道同步波形工作台
├── scripts/
│   └── termux_setup.sh         # 安卓手机 Termux 一键安装与启动脚本
└── tests/
    └── test_analyzer_and_api.py # 39 项单元测试（协议 / DSP 精度 / 全接口）
```
