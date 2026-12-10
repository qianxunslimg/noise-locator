# NL01 二进制协议

版本 1，小端序，固定 48 字节包头：Python `struct.Struct('<4sHHQIIIIIHHB7s')`，C `NL01Header`。

| 字段 | 类型 | 语义 |
| --- | --- | --- |
| magic / version | 4 字节 / uint16 | `NL01` / 1 |
| flags | uint16 | bit0 麦有效，bit1 压电有效，bit2 模拟，bit3 跨外设对齐为软件估计 |
| timestamp_ms | uint64 | UTC 触发毫秒；未校时时为 0。服务存储限制为有符号 64 位非负范围 |
| mic_sample_rate / mic_samples | uint32 × 2 | 双麦每通道采样率 / 立体声帧数 |
| piezo_sample_rate / piezo_samples | uint32 × 2 | 双压电每通道采样率 / 双通道帧数 |
| pre_trigger_ms | uint32 | 触发在采样窗口中的相对位置 |
| mic_spacing_mm / piezo_spacing_mm | uint16 × 2 | 采集端安装距离；服务标定可覆盖分析用距离，不改原始包 |
| trigger_source | uint8 | 1 天花板压电、2 地板压电、3 上麦、4 下麦、5 手动 |
| reserved | 7 字节 | 全 0，未来修改需要版本约定 |

包头后先放 `mic_samples × 2` 个 int16，交错为 `[top, bottom]`；随后是 `piezo_samples × 2` 个 int16，交错为 `[ceiling, floor]`。总长度为 `48 + 4 × (mic_samples + piezo_samples)`。

默认真实事件为 3 秒：144000 双麦帧和 60000 双压电帧，共 816048 字节。模拟事件为 0.4 秒，包含 0.1 秒预触发；它用于软件演示，不模拟真实 DMA 调度。

## 分析与输入边界

`POST /api/events/ingest` 接收二进制包，请求上限 8MiB。协议检查魔数、版本、保留字段、采样率、间距、触发源和长度。分析要求每种传感器至少 32 帧、最长 10 秒、预触发位置位于记录内，麦克风采样率高于 8kHz 以支持 150～4000Hz 滤波。错误输入返回 400，超大请求返回 413。

`Idempotency-Key` 可选，最长 128 个 ASCII 字符。固件以设备标识、随机启动编号、事件序号组成该键，同一事件重试保持包内容和键不变：相同键及数据返回原事件，不重复写盘；相同键对应不同数据返回 409。无该头时每次创建新事件。

## 时间与结果语义

- 原始采样数据保持采集端值。`analysis.json` 保存分析版本、当时标定快照及有效间距。
- `onset_ms` 是从缓冲区起点算起的起跳候选；波形接口的 `start_ms`、`end_ms`、时间数组及 `markers_ms` 均相对于该候选，起跳为 0。
- 概览返回真实下标上的极值点和 `decimated=true`；原始点视图为 false。跨外设对齐估计会在事件详情标明。
- `confidence` 保留历史字段名，`confidence_kind=heuristic_score` 表示规则评分。方向冲突和缺失有效起跳必须允许“不确定”。

## HTTP 入口

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | `/health` | 服务存活 |
| POST | `/api/events/ingest` | 上传 NL01 |
| GET | `/api/events?limit=50&offset=0` | 历史分页，含 has_more |
| GET | `/api/events/{id}` | 详情、标定快照、默认波形 |
| GET | `/api/events/{id}/waveform?start_ms=-5&end_ms=5` | 相对起跳窗口 |
| GET | `/api/events/{id}/audio.wav` | 原始双麦 WAV |
| GET | `/api/events/{id}/export.zip` | 原始数据、分析与 SHA-256 清单 |
| DELETE | `/api/events/{id}` | 删除一条事件 |
| GET / POST | `/api/calibration` | 回读 / 局部更新标定；间距 null 取消覆盖 |
| POST | `/api/simulate` | 四类模拟事件 |

服务面向可信局域网，尚未提供登录、设备鉴权或传输加密。
