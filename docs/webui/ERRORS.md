# 微风的工具包错误码与日志规范

本文件是错误码的**运行手册**：每个对外可见的错误码都必须在这里有一条记录，
说明它意味着什么、用户能做什么、开发者如何自检。码不可重命名、不可复用；
文案（`label` / `hint`）可以随时改写。

## 1. 分层

```
内部错误码（ADB.ROOT_MISSING）
   ↓ 单表映射（backend/app/errors/catalog.py）
meta.collectionState（waiting / unavailable / not_collected / historical）
   ↓
用户文案 + 可执行动作（WebUI、气泡、桌面状态栏）
```

`meta.reason` 是旧字段，取值与历史版本完全一致，**继续保留**；`meta.code` 为
新增字段。消费方应先读 `code`，缺失时回落到 `reason`。

## 2. 码表

| 码 | 集合状态 | 用户可见 | 含义 | 用户动作 | 自检 |
|---|---|---|---|---|---|
| `ADB.ROOT_MISSING` | unavailable | 是 | adbd 以非 root 身份运行（`id -u` ≠ 0），无法读进程内存 | MuMu 设置开启 Root 权限 → 重启模拟器 | `adb -s <serial> shell id -u` 应为 `0` |
| `ADB.DEVICE_NOT_SELECTED` | waiting | 是 | 尚未选择设备 | 在运行设置中选择在线设备 | `adb devices -l` |
| `ADB.DEVICE_OFFLINE` | unavailable | 是 | 所选设备已离线 | 确认模拟器仍在运行，核对地址 | `adb connect <serial>` |
| `ADB.PROBE_FAILED` | waiting | 是 | 本轮探测异常，设备状态待确认 | 等待下一次自动探测 | 查找 `adb.probe` 事件 |
| `ADB.EMULATOR_NOT_RUNNING` | waiting → unavailable | 是 | 模拟器尚未启动（先开微风的工具包再开模拟器） | 启动模拟器；3 分钟监听窗口内会自动接入 | `adb -s <serial> get-state` |
| `ADB.ADDRESS_INVALID` | unavailable | 是 | ADB 路径或连接地址非法 | 重新选择设备 | 检查路径/端口 |
| `ADB.FORWARD_FAILED` | unavailable | 是 | 无法建立 ADB 端口转发 | 重启 adb 后重试 | `adb forward --list` |
| `ENGINE.ARCH_UNSUPPORTED` | unavailable | 是 | 模拟器架构没有对应的设备端内存服务 | 切换受支持的架构或重新构建 | `getprop ro.product.cpu.abilist` |
| `ENGINE.BINARY_MISSING` | waiting | 是 | 找不到 `timeline-garrison` 可执行文件 | 源码运行先构建引擎；发布版重新解压 | `backend/build/garrison_engine/release/` |
| `ENGINE.IPC_FAILED` | unavailable | 是 | 与引擎进程通信失败 | 等自动重连；持续失败重启程序 | 查看 `session.jsonl` 中 `ENGINE.*` |
| `ENGINE.WORKER_CRASH_LOOP` | unavailable | 是 | 采集线程连续崩溃，已暂停重试 | 导出诊断包反馈 | `error_summary.json` 中首个堆栈 |
| `CAPTURE.NOT_IN_MATCH` | waiting | 是 | 未进入卫戍对局 | 进入卫戍战备/对局 | 状态栏阶段显示 |
| `CAPTURE.SCENE_FINISHED` | waiting | 是 | 本局已结算 | 等待下一局 | — |
| `CAPTURE.SCENE_PENDING` | waiting | 是 | 切场/进局瞬间绑定对象尚未就绪 | 无需操作，下一轮自动重试 | `garrison.transition` 时间轴 |
| `CAPTURE.READ_FAILED` | unavailable | 是 | 内存读取失败（含持续无法绑定的情况） | 等待重试；频发则附诊断包 | `error_summary.json` |
| `CAPTURE.READ_TIMEOUT` | unavailable | 是 | PC 卫戍场景采样超过有效期限 | 等待自动重试，频繁发生时导出诊断 | 核对卫戍协议与场景在同一时段的日志 |
| `CAPTURE.FRAME_INCONSISTENT` | unavailable | 是 | 本轮读取跨逻辑帧，守卫拒绝 | 无需操作，下轮自动重读 | `guardRejectedPercent` |
| `CAPTURE.SOURCE_UNAVAILABLE` | unavailable | 是 | 字段级来源不可用 | 无需操作 | 字段状态表 |
| `CAPTURE.NPCAP_MISSING` | unavailable | 是 | 安全模式未检测到 Npcap | 在「运行设置 → 依赖管理」安装 Npcap | 检测驱动状态 |
| `CAPTURE.NPCAP_PERMISSION` | unavailable | 是 | Npcap 网卡访问受限 | 检查驱动访问权限 | 运行设置 |
| `CAPTURE.PC_AUTH_REQUIRED` | waiting | 是 | PC 读取需要用户确认 Windows 只读授权 | 确认系统提示，或切回模拟器后再切换至 PC 端 | `capture.pc.state` |
| `CAPTURE.PC_AUTH_CANCELLED` | unavailable | 是 | 用户取消 Windows 只读授权 | 切回模拟器后再切换至 PC 端 | `capture.pc.state` |
| `CAPTURE.PC_AUTH_TIMEOUT` | unavailable | 是 | 只读授权助手或通道等待超时 | 重新切换至 PC 端并确认 Windows 提示 | `capture.pc.state` |
| `CAPTURE.PC_AUTH_IPC_FAILED` | unavailable | 是 | PC 只读授权助手启动失败或连接已断开 | 重新切换至 PC 端，持续失败时导出诊断包 | `runtime.pc.authorization`、`capture.pc.state` |
| `CAPTURE.PC_PLATFORM_UNSUPPORTED` | unavailable | 是 | 当前运行环境不支持 PC 采集 | 使用 Windows x64 或切换至模拟器 | `capture.pc.state` |
| `CAPTURE.NOT_COLLECTED` | not_collected | 是 | 字段未启用采集 | 在字段策略中启用 | 字段策略面板 |
| `CAPTURE.DETAIL_READ_FAILED` | unavailable | 是 | 详情读取失败（主表不受影响） | 无需操作 | — |
| `CAPTURE.SOURCE_STOPPED` | unavailable | 是 | 引擎或采集已停止 | 重新启用 | 运行设置 |
| `CONTRACT.SCHEMA_INVALID` | unavailable | 是 | 字段契约校验失败 | 附诊断包反馈 | 契约测试 |
| `CONTRACT.UNSUPPORTED_BY_SOURCE` | unavailable | 是 | 来源不支持该字段 | 无需操作 | WS 文档 |
| `DATA.OFFSETS_MISMATCH` | unavailable | 是 | 偏移包与游戏版本不符 | 重新解包对应版本 | `generated_offsets.json` |
| `DATA.NOT_PROVIDED` | unavailable | 是 | 游戏未提供该值 | 无需操作 | — |
| `DATA.RESOURCE_MISSING` | unavailable | 是 | 指定快照或内容未安装 | 在版本清单中核对关卡、图像或资料包 | `resources/snapshots/bundled.json` |
| `DATA.RESOURCE_INVALID` | unavailable | 是 | 资源格式、文件引用或完整性校验失败 | 重新导入完整包，或恢复可用快照 | `resources.activation`、`webui.resources` |
| `DATA.RESOURCE_INCOMPATIBLE` | unavailable | 是 | 清单格式或要求的工具包版本不兼容 | 选择兼容资源版本或升级工具包 | 资源清单的 `version`、`minimumToolkit` |
| `STORAGE.WRITE_FAILED` | unavailable | 是 | 写本地文件失败 | 检查磁盘空间与权限 | 日志目录可写性 |
| `STORAGE.CAPACITY_EXCEEDED` | unavailable | 是 | 磁盘空间或持久配额不足 | 整理存储后重试 | 存储设置中的实际占用和剩余空间 |
| `UI.CAPACITY_EXCEEDED` | unavailable | 是 | 运行时资源或并发预算不足 | 等待其他操作结束，持续发生时缩小单次请求 | 对照请求、缓存或推送事件 |
| `STORAGE.ARCHIVE_SYNC_FALLBACK` | ok | 否 | 归档线程启动失败，当前调用接手写入 | 无需操作 | 查看线程启动异常及后续归档结果 |
| `UI.EXPORT_FAILED` | unavailable | 是 | 导出失败 | 关闭占用文件后重试 | — |
| `STORAGE.READ_FAILED` | unavailable | 是 | 读取运行数据或归档失败 | 检查目录权限和文件完整性后重试。 | 检查文件完整性和权限 |
| `STORAGE.MIGRATION_FAILED` | unavailable | 是 | 目录迁移或校验未完成 | 检查目标目录是否可写及磁盘空间。 | 查看桌面迁移事件 |
| `UI.DESKTOP_BACKEND_FAILED` | unavailable | 是 | 桌面后端启动、退出或连接异常 | 检查本地服务和端口后重新打开工具包。 | 核对桌面启动日志 |
| `UI.DESKTOP_WINDOW_FAILED` | unavailable | 是 | 窗口、渲染进程或系统交互异常 | 重新打开窗口；反复出现时导出诊断。 | 核对窗口事件 |
| `UI.DESKTOP_DATA_FAILED` | unavailable | 是 | 打开数据目录、发行信息或校验失败 | 检查数据目录和版本文件后重试。 | 核对操作类型和发行清单 |
| `UI.DESKTOP_DEPENDENCY_FAILED` | unavailable | 是 | 桌面依赖检测或安装失败 | 在「运行设置 → 依赖管理」重新检测，安装时使用原厂签名文件 | 核对驱动服务与安装返回码 |
| `UI.WEBSOCKET_FAILED` | unavailable | 是 | 本地 WS 启动或运行异常 | 检查监听端口并重新开启服务。 | 核对端口与 WS 日志 |
| `UI.HOST_DISCONNECTED` | unavailable | 是 | 宿主生命周期管道异常 | 重新打开桌面工具包以恢复通信。 | 核对宿主退出顺序 |
| `UI.CALLBACK_FAILED` | unavailable | 是 | 异步回调或状态刷新失败 | 重新打开界面；仍然失败时导出诊断。 | 检查异常栈与回调事件 |
| `UI.PREFERENCE_UNAVAILABLE` | unavailable | 是 | 界面偏好读写降级 | 检查可用空间和配置权限。 | 检查本地配置权限 |
| `UI.ASSET_UNAVAILABLE` | unavailable | 是 | 图像、音效或视觉组件回退 | 刷新界面；仍然出现时检查安装文件和自定义素材。 | 核对资源和降级事件 |
| `UI.REQUEST_FAILED` | unavailable | 是 | 本地服务不可达、超时或返回不可解析的结果 | 确认工具包服务在线后再试。 | 核对服务状态 |
| `UI.REQUEST_REJECTED` | unavailable | 是 | 请求参数、资源、版本或来源无效 | 检查输入或刷新页面后重试。 | 核对 HTTP 状态及操作 |
| `UI.COMMAND_OUTCOME_UNKNOWN` | unavailable | 是 | 命令已开始，HTTP 等待超时（504） | 先查看操作结果，避免重复提交。 | 对照 `webui.command.late` 日志 |
| `UI.ACTION_FAILED` | unavailable | 是 | 未分类的界面或命令执行异常 | 重试；持续失败时导出诊断。 | 查看对应会话异常栈 |

## 3. 日志格式

预算检查在请求获准前拒绝操作时沿用 HTTP 503，错误码区分运行时容量和持久存储配额。实际写入遇到磁盘空间不足时返回 HTTP 507。客户端根据错误码提示恢复动作，涉及写入的请求由用户决定是否重试。

磁盘只有一种格式：`data/logs/session_<sid>.jsonl`，一行一个 JSON 对象。

字段（顺序固定，均为保留键，上下文不得占用）：

| 字段 | 说明 |
|---|---|
| `ts` | 本地 ISO-8601，毫秒精度，带时区 |
| `lvl` | `trace` / `debug` / `info` / `warn` / `error` |
| `sev` | OpenTelemetry 严重度数字：1/5/9/13/17 |
| `seq` | 会话内单调序号 |
| `evt` | 事件名，点分，如 `capture.unavailable` |
| `code` | 错误码，正常事件为 `null` |
| `dom` | 域：`adb`/`engine`/`capture`/`contract`/`storage`/`data`/`ui` |
| `scope` | 所属区间：`global`/`overview`/`garrison`/`roguelike`；缺少归属证据时为 `null` |
| `sid` | 会话 ID（与 `session_*.jsonl` 同名） |
| `th` | 线程名 |
| `msg` | 人类可读文本 |
| `ctx` | 有界上下文（≤24 键，单值 ≤400 字符） |
| `exc` | `{type,msg,stack}`，仅 ERROR |

级别策略：

- `error`：用户可见失败且需要动作，或未捕获异常。**必须带 `code` 与堆栈。**
- `warn`：退化但自愈（重连、守卫拒绝、短读）。同一区间的 `code+evt` 每 20 秒最多 1 条，
  被抑制的条数在下一条的 `ctx.suppressed` 中报告。
- `info`：生命周期迁移（进局、换局、引擎启停），只在状态变化时写。
- `debug` / `trace`：默认关闭，`TIMELINE_LOG_LEVEL=debug|trace` 打开。

`capture.source_changed` 在客户端模式切换生效后记录前后来源及来源代际，并触发一次切换气泡。
错误码由错误目录定义。区间由事件的产生方确定，共用功能在提交操作或开始采样时记录归属，
异步完成或报错时沿用原区间。日志表按区间独立筛选，缺少字段的旧记录显示「—」。
气泡沿用同一标记，切换页面仅显示当前区间和全局。后台事件继续写入日志。
`capture.pc.state` 记录 PC 状态迁移，包含采集代际、战局会话、字段策略代际、最近有效帧及失败范围。
`capture.pc.scope` 按采集上下文、字段组和错误码限频记录失效，已记入日志的故障恢复时写一条恢复记录。实时字段状态逐次发布。
卫戍增强模式按对局、回合和阶段记录详情字段的读取错误，战报子字段见 `garrison.pc.report_field`。场景部分详情读取失败（`CAPTURE.DETAIL_READ_FAILED`）只进入诊断日志，字段继续按原采集状态显示。采集连接和整体场景故障沿用各自的提醒规则。
同范围内，战时敌人的类型、实例编号、敌人编号或名单容量校验失败时，`garrison.pc.enemy_field` 记录对应字段。跨帧仍按原有规则处理。
帧守卫连续拒绝时，用单调时间给主采集保留 1 秒恢复窗口。到期后将失败范围标记为不可用，仍通过校验的独立时钟可以继续发布。

每个会话的 JSONL 达到 8 MiB 时轮转，另保留 3 个备份。整个日志目录的诊断文件共用 **300 MB（300,000,000 字节）**。后端启动时先清理最后写入已超过 7 天的历史文件，再执行容量检查。运行中追加日志、生成文本或 ZIP，以及 Electron 离线写入备用日志时也会检查容量。

容量届满时，按文件最后写入时间从旧到新释放所需空间，同一时间按文件名排序。预算包括已轮转的会话日志、故障日志和工具包在日志目录内生成的诊断导出。活动写入和正在生成的导出受保护，被系统占用的历史文件会跳过。可释放空间不足时，后端保留有界内存记录，Electron 将本条诊断写到标准错误，导出任务反馈失败。用户另存的文件、个人素材和游戏战报有各自的存放位置。

### Electron 与 WebUI

浏览器与 Electron 共用本地同源接口 `POST /api/diagnostics/event`。浏览器上报偏好、素材、请求、导出和操作失败等固定事件。桌面进程提交已登记的错误码和操作。请求上限 2 KiB，调用位置最多 12 行，仅接受脚本文件名、行号和列号。HTTP 服务为失败的 JSON 请求返回 `code`，并在日志记录操作类别及 HTTP 状态。前端直接使用这个码，避免为同一次失败再次上报。取消操作和备用窗口正常交还实时连接无需上报。

桌面后端尚未就绪或无法接收事件时，Electron 在日志目录写入 `session_*_desktop.jsonl`。目录取 `TIMELINE_LOG_DIR` 或当前数据目录下的 `logs`。启动错误弹窗提供实际落盘路径。渲染进程首次退出后自动恢复记 WARN，需要用户处理的崩溃记 ERROR。受支持的系统错误名（如 EACCES、ENOSPC）保存在 ctx.systemCode。脱敏的 JavaScript 调用位置存入 `exc.stack`。

## 4. 诊断包

`一键打包日志` 产出的 ZIP 包含：

| 条目 | 内容 |
|---|---|
| `session.jsonl` | 原始结构化日志（唯一事实来源） |
| `session.log` | 同上记录的文本投影，供人阅读 |
| `fault.log` | `faulthandler` 崩溃栈（如有） |
| `diagnostics.txt` | 环境快照（版本、ADB、ABI、游戏包） |
| `runtime_context.json` | 运行时上下文 |
| `error_summary.json` | 各错误码计数、首次/末次出现时间 |

## 5. 气泡文案规范

偶发丢包引起的跨帧、缺帧只记日志和采集指标。单个跨帧或全部由跨帧引起的详情缺失均静默重试。连接中断、权限丢失和独立的持续读取错误仍按各自错误码提醒。

气泡是「一句话结论」，不是错误详情页：

1. **一行**，≤ 14 个汉字；不带换行、不带分号堆叠。
2. **只讲结论或动作**，动词开头（「请开启模拟器 Root」「请先选择模拟器」）。
3. **不出现**：错误码、异常类名、堆栈、`hint` 处置长句、路径、端口、内部术语
   （偏移包、契约、守卫、帧号）。这些留在面板、`session.jsonl` 与诊断包里。
4. 持续故障的同一错误码在 90 秒内只弹一次。明确恢复后清除该码的冷却，再次故障可立即提醒。错误恢复提示写「已恢复正常」，协议与采集状态使用对应的回合提示。
5. 错误码只进 `session.jsonl`、`/api/health`、`error_summary.json` 和面板，
   用户需要反馈时截图面板即可。

对应实现：`backend/app/services/error_notice.py`；标签来自码表 `label`，
`hint` 仅用于文档与面板。新增码时标签长度由测试 `test_every_public_label_is_bubble_sized` 把关。

## 6. 扩展规则

1. 新增码：在 `backend/app/errors/catalog.py` 登记 → 补本文件表格 → 有用户可见
   行为时补 WebUI 文案 → 至少一个测试。
2. 禁止把参数塞进码（`ADB.PORT_16416` 不允许），参数放 `ctx`。
3. 禁止用异常表达预期状态；预期状态走返回值（`Outcome`），异常只用于意外。
4. `except ...: pass` 一律禁止；至少要记录 `code` 与堆栈。
