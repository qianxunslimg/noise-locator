<div align="center">

# 🔊 noise-locator

**半夜天花板“咚咚咚”，楼上不认、楼下喊冤、物业要证据？**<br/>
**用 ~¥50 硬件 + 闲置手机/电脑，把「楼上还是楼下」拍成毫秒级四通道原始波形**

[![CI](https://github.com/qianxunslimg/noise-locator/actions/workflows/ci.yml/badge.svg)](https://github.com/qianxunslimg/noise-locator/actions/workflows/ci.yml)
[![ESP32-S3](https://img.shields.io/badge/MCU-ESP32--S3--N16R8-E7352C?logo=espressif&logoColor=white)](#-硬件清单与安全接线)
[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](#-30-秒免硬件跑起来)
[![Docker Compose](https://img.shields.io/badge/Docker-Compose_v2-2496ED?logo=docker&logoColor=white)](#-30-秒免硬件跑起来)
[![Web UI](https://img.shields.io/badge/Web_UI-Zero_Dependency_Canvas-F59E0B)](#-看一眼波形就知道真相)
[![License](https://img.shields.io/badge/Platform-Linux_%7C_macOS_%7C_Termux-10B981)](#-安卓手机-termux-部署)

[为什么折腾这个](#-为什么折腾这个) •
[双引擎原理](#-双引擎怎么把方向抠出来) •
[架构与时序](#-系统架构与抓拍流程) •
[30 秒免硬件体验](#-30-秒免硬件跑起来) •
[硬件与防坑接线](#-硬件清单与安全接线) •
[固件烧录与手机部署](#-固件烧录与手机部署) •
[开发 / 协议 / 验收文档](docs/development.md)

<br/>

<img src="docs/assets/preview.png" alt="noise-locator 四通道毫秒级波形工作台预览" width="96%" />

<sub>👆 模拟「楼上敲击」放大到 <b>起跳瞬间 ±5 ms</b>：红线（天花板压电）在 0.00 ms 率先起跳，蓝线（地板压电）晚 0.80 ms 且振幅小 15 dB；橙线（上方麦）先到，绿线（下方麦）晚 2.33 ms——肉眼一眼分高下。</sub>

</div>

---

> **只接一块震动模块？** 使用 [Windows 单路 USB 记录器](docs/windows-usb.md)，把 AO 接到 GPIO4。可直接在电脑上记录和回看，也可通过 USB 配置 Wi-Fi，向局域网接收端发送每秒摘要。

## 💡 为什么折腾这个？

在钢筋混凝土住宅里，**靠耳朵听“楼上还是楼下”几乎等于抽盲盒**：楼下砸顶沿着剪力墙传上来，听感照样像从头顶砸下来；拿手机录个视频，既录不清低频撞击，也证明不了方向。

| 场景痛点 | 传统做法（人耳 / 分贝仪 / 手机录像） | 🔊 noise-locator 方案 |
| :--- | :--- | :--- |
| **结构传声真假难辨** | 剪力墙四处反射，楼下敲顶听着也像楼上跺脚 | **双压电片紧贴天花板 + 地板**（20 kHz/ch），同轴对比**峰值能量差（dB）+ 首达波先后** |
| **空气声没有方向感** | 单麦克风只知道“很吵”，看不出声音从哪来 | **双 INMP441 共用 I2S 总线**（48 kHz 立体声），跑 **GCC-PHAT 互相关**算精确延迟 `Δt` |
| **响完才开录早就晚了** | 等听见声音再掏手机，最关键的前 2 毫秒“首达波”早没了 | **ESP32-S3 预触发环形缓存**：死死留住**触发前 0.5 秒 + 后 2.5 秒**完整四通道原始采样 |
| **混响叠成一团看不懂** | 常规波形图缩成一坨毛线，5 ms 后全是墙壁回声 | **零依赖毫秒级同步缩放画布**：一键切到 **`±5 ms` 起跳瞬间**，谁先动、谁峰值高一目了然 |
| **证据散落不好发给物业** | 截屏、录音文件乱七八糟 | 每次事件自动归档 `event.nl01` + 立体声 `audio.wav` + `analysis.json`，**一键导出带 SHA-256 清单的 ZIP** |

---

## 🎯 双引擎怎么把方向抠出来？

建筑噪音分**固体撞击**和**空气传声**两路，单押一边都容易翻车，所以直接上**双引擎交叉印证**：

| 引擎 | 传感器怎么贴 | 采样率 | 背后物理 | 怎么看结论 |
| :--- | :--- | :---: | :--- | :--- |
| **🧱 结构震动引擎** | 压电 #1 贴**天花板**<br>压电 #2 贴**地板** | `20 kHz × 2`<br>(0.05 ms/点) | 混凝土声速 ~3500 m/s，跨层绕承重墙大幅衰减 | 天花板峰值更高且先起跳 (`Δt > 0`) → 偏向**楼上**；反之 → **楼下** |
| **🎙️ 空气声学引擎** | INMP441 #1 挂**上方**<br>INMP441 #2 挂**下方**<br>默认竖直间距 **80 cm** | `48 kHz × 2`<br>(0.02 ms/点) | 空气声速 343 m/s，80 cm 最大延迟 **2.33 ms（~112 点）** | GCC-PHAT 延迟 `Δt > 0` → **上方先到**；`Δt < 0` → **下方先到**；`Δt ≈ 0` → **同层/水平** |

- **双引擎一致** → 给出明确方向与规则评分；
- **双引擎打架**（比如楼板结构反射和空气声方向相反）→ **老老实实标成「不确定」**，绝不强行甩锅，把原始四通道波形留给你放大细看。

> [!NOTE]
> **实话实说（验证边界）**：页面上的方向结论和规则评分属于**启发式辅助定位**，不能把模拟评分等同于真实房屋里的实测准确率；两颗麦也无法单独锁定具体门牌号。另外 I2S 与 ADC 跨外设采用软件窗口对齐（非硬件锁相），真实房间里安装耦合、反射和多声源情况务必按 [硬件验收指南](docs/validation.md) 做现场验证。

---

## 🧭 系统架构与抓拍流程

### 总体数据流

```mermaid
flowchart LR
    subgraph WALL["📡 墙面四通道传感器"]
        P1["🔴 天花板压电 (AO)"]
        M1["🟠 上方 INMP441 (L)"]
        M2["🟢 下方 INMP441 (R)"]
        P2["🔵 地板压电 (AO)"]
    end

    subgraph MCU["⚡ ESP32-S3-N16R8（挂墙中段）"]
        CAP["非阻塞采集 + 溢出恢复<br/>I2S 48kHz · ADC1 20kHz/ch"]
        BUF["8MB PSRAM 预触发环缓<br/>锁定 前0.5s + 后2.5s"]
        LED["🌈 板载 RGB 指示灯<br/>红/蓝=触发 · 黄=上传 · 绿=空闲"]
        UP["幂等重试上报 (最多5次)<br/>NL01 二进制帧"]
    end

    subgraph SRV["🧠 Docker / 闲置安卓 Termux"]
        API["FastAPI (:8765)<br/>SQLite + WAV + ZIP(SHA-256)"]
        DSP["首达波 + 能量比 + GCC-PHAT<br/>冲突自动回退「不确定」"]
        UI["📊 零依赖四通道波形工作台<br/>±5ms 缩放 · 音频回放 · 标定"]
    end

    P1 & P2 & M1 & M2 --> CAP --> BUF --> UP
    CAP --> LED
    UP -->|"HTTP POST /api/events/ingest"| API
    SIM["🧪 四场景模拟器"] --> API
    API --> DSP --> UI
```

### 为什么绝不错过最关键的前 2 毫秒？

```mermaid
sequenceDiagram
    participant Bang as 💥 突然一声“咚”
    participant S3 as ⚡ ESP32-S3 (PSRAM 环缓)
    participant API as 🧠 FastAPI + DSP
    participant You as 👀 浏览器波形台

    Note over S3: 平时静默滚动写满 PSRAM 环缓（0 流量、不打扰网络）
    Bang->>S3: 震动/声压冲破动态底噪阈值
    S3->>S3: 锁住前 500ms 历史 + 续录 2500ms 完整四通道
    S3->>API: POST NL01 原始帧（带幂等键，断网自动重试）
    API->>API: 去直流 + 压电首达波/dB + 双麦 GCC-PHAT + 存立体声 WAV
    You->>API: 点开事件 → 一键放大「起跳瞬间 ±5ms」
    API-->>You: 四通道原始采样点对齐呈现 + 一键导出证据 ZIP
```

---

## 🚀 30 秒免硬件跑起来

快递还在路上？先用 **Docker Compose** 在电脑上把整套系统跑起来，内置的物理模拟器就能直接出上面预览图里的效果：

```bash
git clone https://github.com/qianxunslimg/noise-locator.git
cd noise-locator
docker compose up -d --build --wait app
```

浏览器打开 👉 **http://127.0.0.1:8765**

1. 点顶部任意模拟按钮（`模拟楼上敲击` / `模拟楼下敲击` / `模拟楼上空气声` / `模拟隔壁噪音`）；
2. 点波形栏 **`起跳瞬间 ±5ms`**，拉动鼠标框选放大，听一下立体声录音，再试试 **`导出事件 ZIP`**！

```bash
# 跑全套回归测试（Python / NL01协议 / API / 固件主机逻辑 / 脚本）
docker compose run --build --rm test

# 对运行中的服务跑一遍 HTTP 闭环冒烟（只清理脚本自己造的模拟事件）
python3 scripts/smoke_test.py

# 热重载开发模式（端口 8766，独立数据卷，改代码自动生效）
docker compose up --build dev
```

> [!TIP]
> 要让局域网里的 ESP32 或手机访问电脑服务：复制 `.env.example` 为 `.env`，把 `NOISE_LOCATOR_BIND` 改成 `0.0.0.0`，再执行 `docker compose up -d app`。服务面向可信局域网、无登录鉴权，**切勿直接映射到公网**。

<details>
<summary>🐍 不用 Docker？原生 Python 启动方式</summary>

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m pytest -q
python -m uvicorn server.app:app --host 127.0.0.1 --port 8765
```

</details>

---

## 🔩 硬件清单与安全接线

### 采购清单（约 ¥50 搞定）

| 物料 | 数量 | 选购 / 避坑提醒 |
| :--- | :---: | :--- |
| **ESP32-S3-N16R8 开发板** | 1 | 16MB Flash + 8MB OPI PSRAM（强烈建议选**已焊排针版**） |
| **INMP441 全向麦模块** | 2 | 买无焊版的话需要自备电烙铁 |
| **压电震动敲击模块** | 2 | 蓝色小板 + 陶瓷压电片，**必须带 `AO` 模拟输出口** |
| **400孔面包板 + 杜邦线** | 1 套 | 方便两颗 INMP441 共用 `SCK / WS / SD / 3V3 / GND` |
| **1.5m 双绞线 × 2** | 2 根 | 家里剪根**废旧网线**就够（抗 50Hz 干扰吊打普通杜邦线） |
| **蓝丁胶 / 纳米无痕胶** | 若干 | 把压电片压紧贴在**硬水泥顶 / 瓷砖地板**，两块粘贴材料尽量一致 |

### ESP32-S3-N16R8 安全引脚表

> [!CAUTION]
> - **死守禁区 `GPIO33 ~ GPIO37`**：N16R8 内部八线 PSRAM 占用，接了直接炸板重启！
> - **INMP441 只能接 `3V3`**：接 5V 秒烧！压电模块同样接 `3V3`，保护 ADC 输入范围。
> - **压电固定走 ADC1（GPIO1~10）**：ESP32-S3 的 ADC2 与 Wi-Fi 冲突，本固件固定使用 `GPIO4` / `GPIO5`。

| 传感器 | 模块引脚 | 接 ESP32-S3 | 说明 |
| :--- | :--- | :---: | :--- |
| **天花板压电** | `VCC` / `GND` / `AO` | `3V3` / `GND` / **`GPIO4`** | `ADC1_CH3` |
| **地板压电** | `VCC` / `GND` / `AO` | `3V3` / `GND` / **`GPIO5`** | `ADC1_CH4` |
| **上方 INMP441** | `VDD` / `GND` / `L/R` | `3V3` / `GND` / **`GND`** | `L/R` 接地 = **Left 声道** |
| **下方 INMP441** | `VDD` / `GND` / `L/R` | `3V3` / `GND` / **`3V3`** | `L/R` 接 3.3V = **Right 声道** |
| **两麦共用 I2S 总线** | `SCK` / `WS` / `SD` | **`GPIO15`** / **`GPIO16`** / **`GPIO17`** | 先短线验证再拉到 80cm 间距 |
| **板载 RGB 指示灯** | — | **`GPIO48`** | 绿=空闲 · 红/蓝=触发侧 · 黄=上传 · 紫=失败 |

### 墙面布线防坑图（看懂这张图省下 3 小时排杂波）

```text
  [天花板硬面] ── 压紧贴合 ── [黑色压电片] ═短线═ [蓝色小板] ════ 1.5m 双绞线(网线) ════╗
                                                                                     ║
  [墙中上 +40cm] ─────────── [INMP441 上麦 (L/R→GND)] ──── 杜邦线 ─────────┐         ║
                                                                           ▼         ▼
  [墙面中段 1.4m]                                                    ┌───────────────────┐
                                                                     │  ESP32-S3-N16R8   │
                                                                     └───────────────────┘
  [墙中下 -40cm] ─────────── [INMP441 下麦 (L/R→3V3)] ──── 杜邦线 ─────────┘         ▲
                                                                                     ║
  [硬质地板面] ── 压紧贴合 ── [黑色压电片] ═短线═ [蓝色小板] ════ 1.5m 双绞线(网线) ════╝
```

> [!WARNING]
> **延长线只接 `[蓝色小板] ↔ [ESP32]` 这一段！**
> 千万别拉长 `[黑色压电片] ↔ [蓝色小板]` 那两根细线——压电片原始阻抗极高，拉长 1.5 米直接变成收音机天线，波形里全是 50Hz 工频嗡嗡声。

---

## 🔧 固件烧录与手机部署

### 1. 烧录 ESP32-S3 固件（PlatformIO）

先复制本地配置模板（`config.local.h` 已被 `.gitignore` 忽略，不会误提交 Wi-Fi 密码）：

```bash
cp firmware/include/config.local.h.example firmware/include/config.local.h
# 编辑 config.local.h：填入你的 Wi-Fi 名称、密码和服务端局域网 IP
```

使用独立虚拟环境编译烧录（固件固定 `espressif32@6.9.0` / Arduino 2.0.17 / ESP-IDF 4.4.7）：

```bash
python3 -m venv .venv-pio
source .venv-pio/bin/activate
python -m pip install platformio==6.1.18
pio run --project-dir firmware --target upload
pio device monitor --project-dir firmware
```

**串口实用指令**：输入 `t` 手动触发一次抓拍验证链路；输入 `c` 统计 10 秒四通道峰值/RMS 方便桌面标定。

### 2. 安卓手机 Termux 部署（非 Root / Root 都能跑）

在闲置安卓手机上安装 [F-Droid 版 Termux](https://f-droid.org/packages/com.termux/)：

```bash
pkg install git -y
git clone https://github.com/qianxunslimg/noise-locator.git
cd noise-locator
bash scripts/termux_setup.sh          # 首次安装依赖并启动
bash scripts/termux_setup.sh --serve  # 后续一键启动
```

- **非 Root 手机**：关闭 Termux 电池优化并在多任务锁定后台；
- **Root 手机**：可额外配合 ACC 将充电上限锁在 50%~60%，长期插电挂机更安心。

---

## 📚 进阶文档与项目结构

| 文档 | 内容 |
| :--- | :--- |
| 🛠️ [开发与调试指南](docs/development.md) | Docker 热重载、VS Code 断点调试、单测选择、数据卷备份与恢复 |
| 🧪 [硬件验收与边界说明](docs/validation.md) | 桌面验证 → 墙面标定步骤、双压电顺序扫描延迟与真机验收清单 |
| 📡 [NL01 二进制协议规范](docs/protocol.md) | 48 字节小端包头字段定义、幂等重试头与兼容性规则（接口文档见运行服务 `/docs`） |

<details>
<summary>📁 展开查看仓库目录树</summary>

```text
noise-locator/
├── firmware/                   # ESP32-S3 PlatformIO 固件
│   ├── include/config.h        # 引脚、采样率、触发默认配置
│   ├── include/config.local.h.example  # 本地 Wi-Fi / 服务端地址模板
│   ├── include/capture.h       # 可在主机侧单测的 ADC 解码与窗口边界
│   ├── include/protocol.h      # 48 字节 NL01 协议头
│   └── src/main.cpp            # 采集、预触发、重试上传、RGB 灯与串口诊断
├── server/                     # FastAPI 后端、DSP 引擎、标定、存储与零依赖 Web UI
├── tests/                      # Python / API / 协议 / 固件主机逻辑回归测试
├── scripts/                    # Termux 启动脚本与 HTTP 冒烟验证
├── docs/                       # 开发、协议、硬件验收与预览图
├── compose.yaml / Dockerfile   # app / dev / test 容器编排
└── .github/workflows/ci.yml    # 容器测试 + HTTP 冒烟 + 固件交叉编译 CI
```

</details>
