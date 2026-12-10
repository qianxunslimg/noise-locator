# 开发、调试与运行

## 结构与职责

本项目由一个 Python 服务和一个 MCU 固件组成。SQLite 元数据和采样文件都由服务进程管理，不需要另外启动数据库或前端服务。

| 目录 / 文件 | 职责 |
| --- | --- |
| `server/protocol.py` | NL01 二进制编解码和字段检查 |
| `server/calibration.py` | 标定字段、范围和默认语义 |
| `server/analyzer.py` | 分析输入约束、DSP、融合判断、波形切片 |
| `server/storage.py` | 标定原子写入、事件归档、SQLite、幂等、留存、导出 |
| `server/app.py` | HTTP 参数、错误码、线程池调度和页面托管 |
| `server/static/index.html` | 无构建步骤的浏览器 UI |
| `firmware/` | 采集、触发、窗口保护、网络上传 |
| `tests/` | 接口/DSP 回归、固件主机逻辑、启动脚本和 JS 检查 |

改动协议时同时检查 Python 和 C 包头；改动分析时增加包含失败场景的测试；改动部署入口时执行真实启动和 HTTP 冒烟验证。不要将采样文件、密钥或本地配置加入版本控制。

## 三种 Compose 流程

在仓库根目录操作：

```bash
# 正常运行：镜像内包含源码，数据卷为 events
docker compose up -d --build --wait app

# 开发：源码只读挂载，Python 热重载，数据卷为 dev-events
docker compose up --build dev

# 测试：读取当前源码，用临时目录，不挂载上述数据卷
docker compose run --build --rm test
```

运行端口默认 8765，开发端口 8766。`dev` 和 `test` 放在 profiles 内，普通 `docker compose up` 只启动 app；显式指定服务名会启动该服务。

只有 Python 源码变化时，开发服务自动重载；HTML 保存后刷新页面。依赖、Dockerfile 或系统编译工具变化时重新 `--build`。镜像将依赖安装与源码复制分层，普通代码改动无需重复安装工具链。

```bash
# 查看各服务状态、日志和进程
docker compose ps
docker compose logs -f app
docker compose logs -f dev

# 单个测试文件或场景
docker compose run --rm test python -m pytest tests/test_regressions.py -q
docker compose run --rm test python -m pytest -k opposite_modalities -q

# 容器内执行 Python 交互调试
docker compose exec dev python

# 真正走 HTTP 的模拟、分析、波形、音频、导出和删除
python3 scripts/smoke_test.py --base-url http://127.0.0.1:8766
```

`smoke_test.py` 创建四条模拟事件并删除这四条记录，不修改标定。建议对开发实例执行，避免在接近留存上限的实际采集实例中因新增模拟事件触发旧事件清理。

## VS Code 断点调试

仓库提供 `.vscode/launch.json`，需安装 Python 和 Python Debugger 扩展。

**本地进程：** 建立 `.venv`、安装 `requirements-dev.txt`，在 VS Code 选择该解释器，运行“后端：本地断点调试”。它监听 8766，数据写入被忽略的 `.local-data/`。断点调试不启用自动重载，避免子进程影响断点。

**Compose 进程：** 先停止占用开发端口的 dev，再启动等待调试器的容器：

```bash
docker compose stop dev
docker compose run --rm --service-ports dev \
  python -X frozen_modules=off -m debugpy --listen 0.0.0.0:5678 --wait-for-client \
  -m uvicorn server.app:app --host 0.0.0.0 --port 8765
```

然后在 VS Code 运行“后端：连接 Compose 调试”，访问 http://127.0.0.1:8766 触发请求。5678 只绑定宿主机 loopback；不要公开调试端口。结束时 Ctrl+C 停止临时容器。

## Python 原生开发

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m pytest -q
NOISE_LOCATOR_DATA_DIR=.local-data python -m uvicorn server.app:app --reload --port 8766
```

本机没有 g++/Node 时，相应的固件主机测试/JS 检查会显示 skip；Compose 测试镜像带有这些工具，提交前须执行完整容器测试。测试会使用并清理专属临时目录。

## 数据与备份

| 入口 | 数据位置 | 删除容器后 |
| --- | --- | --- |
| Compose app | `noise-locator_events` 命名卷 | 保留 |
| Compose dev | `noise-locator_dev-events` 命名卷 | 保留 |
| Compose test | 每次测试的临时目录 | 测试结束清理 |
| 原生 uvicorn | 默认 `server/data/`，或环境变量指定目录 | 保留 |
| VS Code 本地调试 | `.local-data/` | 保留 |

事件 ZIP 适合保存或分享单条记录，包含原始采样、WAV、分析版本/标定快照和文件哈希。完整备份需要同时保存 SQLite 与事件文件。下面先停止 app，避免在数据库与采样写入途中打包；辅助容器继承 app 的同一个卷：

```bash
docker compose stop app
mkdir -p backups
docker compose run --rm --no-deps -T app tar -C /data -czf - . > backups/noise-locator-data.tar.gz
docker compose start app
```

恢复应在已停止的独立实例或空卷中执行，防止把旧数据库和新采样目录混在一起。普通 `docker compose down` 保留数据；**`docker compose down -v` 会删除该 Compose 项目的数据卷**，仅用于明确不要保留的测试实例。

留存上限默认关闭。可在 `.env` 设置 `NOISE_LOCATOR_MAX_EVENTS=1000` 后重新创建 app；下一条事件写入会清理最旧记录，幂等键也随被删除记录清理。配置修改前导出重要事件。

## 固件开发

```bash
python3 -m venv .venv-pio
source .venv-pio/bin/activate
python -m pip install platformio==6.1.18
pio run --project-dir firmware
pio run --project-dir firmware --target upload
pio device monitor --project-dir firmware
```

固件工具链与 Python 服务使用不同虚拟环境，避免 PlatformIO 对 Click/Starlette 等依赖的约束影响服务。`config.local.h` 由示例复制，不进入 Git 或 Docker 构建上下文。

主机测试会执行生产代码中的 ADC 解码和采样窗口状态；交叉编译检查实际 Arduino/IDF 接口。硬件采样频率、通道顺序、安装耦合和跨外设时间偏差仍需[上板验收](validation.md)。

## 依赖与 CI

- `server/requirements-web.txt` 固定 Web 运行依赖；`server/requirements.txt` 加入桌面数值库；`requirements-dev.txt` 加入测试和断点调试依赖。
- Termux 的 NumPy/SciPy 使用系统预编译包，不强行安装桌面 wheel；需要单独记录手机的实际版本。
- 更新依赖时，先改对应版本，再重新构建并运行 Compose 测试及 HTTP 冒烟。不要直接用整台电脑的 `pip freeze` 覆盖项目依赖。
- GitHub CI 分别运行容器回归/HTTP 冒烟与 ESP32-S3 编译，固件构建产物保留 7 天。CI 编译通过不等于完成实板验收。
