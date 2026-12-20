# Electron 统一前端

正式 UI 只有 `desktop/src/renderer/` 一套。通用模式、卫戍模式、排轴工具、日志、手动寻址和迷你窗口均由 Electron 管理。Python 保留 QtCore 事件循环、采集 worker、发布服务及无界面权限助手，不创建 Qt/Tk 窗口。

```text
package.json / package-lock.json       工作区、统一依赖锁与构建入口
desktop/
  src/
    main/                             窗口、后台进程、日志、文件操作与 IPC 边界
    preload/                          最小宿主能力桥接
    renderer/
      app/                            工作台入口、插件宿主适配
      features/
        general/                      通用状态与敌人迷你窗口
        garrison/                     卫戍采集展示、战报、本席操作记录
        timeline/                     Vue 排轴编辑器
        logs/                         诊断日志
        addressing/                   手动寻址流程
      shared/                         表格、字段灯、地图、策略、资源索引、主题
      addressing/ / enemy-mini/       对应窗口 HTML 入口
      timeline-tool/                  排轴 HTML 入口
  scripts/                            构建、资源/产物校验、发布
  test/                               单元、真实浏览器与 Electron 验收
  dist/                               单次构建产物，自动生成，不提交
plugins/breeze/
  plugin.json / package.json
  src/                                小微风独立生命周期、动效、布局与宿主接口
  resources/                          插件独占图片、字体、许可及清单
  test/
resources/
  catalog.json / sources.json          核心资源标识、来源、原始字节哈希
  images/                             app、ui、backgrounds、operators、enemies、items、effects
  metadata/                           肖像等结构化映射
backend/
  run.py / desktop_app.py              后台与权限助手启动入口
  app/
    runtime/                          QtCore 控制器及采集、生命周期、寻址、权限模块
    models/                           无 UI 的敌人、干员、通知等模型
    services/                         HTTP/SSE/WS、资源库、存储、日志
    errors/                           稳定错误码和异常体系
game_data/                            游戏表、偏移、商店映射与校验清单
tools/                                采集、解析和构建工具
```

## 构建与启动

在仓库根目录安装 Python 依赖和 Node 工作区依赖，执行 `npm ci`。需要 Node 22.13 或更新的受支持环境。运行 `npm start` 会先构建完整前端，再启动 Electron；后台由桌面宿主管理。可通过 `BREEZE_PYTHON` 明确指定 Python 解释器。

`npm run build` 一次构建主进程、preload、工作台 ESM 与 Vue 排轴页面。工作台保留已有 DOM、CSS 和 ESM 模块边界；Vue 使用 Vite 编译，未以静态源码冒充可运行的排轴页。

开发热更新可先运行 `python backend/run.py --webui --webui-port 8774`，再运行 `npm run dev`。开发代理仅接受显式的 `http://127.0.0.1:端口`；需要更换后台端口时设置 `BREEZE_DEV_BACKEND`。生产 HTTP 服务仍执行自身的 Host、Origin 和请求容量校验。

## 工作区持久化

肉鸽条件、干员预设布置和排轴恢复通过本机 `/api/workspaces/` 接口保存到 `data/storage/workspaces.sqlite3`，实际路径跟随工具包的数据目录设置。Python 后台使用分表及短事务处理写入。肉鸽条件验证当前探索和节点，首次保存入队并在同一事务内限制为 30 局。布置每次更新单个方案及相关编队，新资源引用在提交前校验。排轴恢复使用一个最近工作区。

旧版浏览器存档只有在数据库确认迁移后才会清理。自动恢复、卫戍归档和资源对象由各自的生命周期管理。工作区请求在 HTTP 工作线程执行，采集线程照常发布带身份和来源帧的实况快照。

## 资源和插件边界

核心图片统一由 `resources/catalog.json` 管理，以资源标识和稳定 URL 加载。插件图片与字体保留在 `plugins/breeze/resources/`，核心主题不反向引用插件私有资源。生产包中两类资源各一份，分别位于 `resources/art/` 和 `resources/plugins/breeze/resources/`，由后台同源提供。

用户上传图片进入可写数据目录 `data/art/`，以内容哈希管理文件、缩略图及引用；插件布局和绑定位于 `data/plugins/breeze/`。旧图片库按稳定迁移标识导入，保留原资源 ID、排序与绑定。旧库不会在迁移时删除。迁移记录不依赖工具包安装绝对路径，移动整个目录不会重复导入。

插件通过注入的宿主能力访问设置、诊断、窗口及资源，导入模块不会自动创建 DOM。mount/unmount 管理事件、订阅、定时器与样式；插件不自行建立重复的时钟采集连接。

## 功能和通信边界

- 主窗口继续消费原有 HTTP/SSE/WS 合同，字段来源帧、会话、采集开关和失败恢复语义保留。
- 通用敌人迷你窗口使用同源 BroadcastChannel 接收主窗口投影；没有接收窗口时不构造传输快照。锁定后的滚轮/右键由后台只读输入桥转送，HWND、父进程、区域、DPI 与配置代际均校验。
- 工作台各模式的一级便签按 `details.index-note` 自动接入悬浮能力。稳定 ID 采用 `overview-`、`roguelike-` 或 `garrison-` 前缀，通用战斗模块按原规则在通用和肉鸽模式共享。签头负责拖动，标题保留原生折叠语义。面板节点通过同源沙箱子窗口转移，保留表格、筛选和事件处理。地图与表格的视口监听跟随节点所在窗口。主进程校验窗口和模式，按显示器可用区域定位。主窗口最小化时只更新已展开的悬浮面板，配置只在用户放置便签后记录位置。
- 拖回时，工作台中央纸签的裁角轮廓作为主进程的放手判定区域。拖动标识约束位置更新与放手指令，蒙版只反馈当前拖动状态。命中时暖光在固定范围内渐亮、淡出一次，归位箭头先动，提示文字随后逐字轻跳。动画与重触发缓冲只影响视觉反馈。
- 表格列偏好跨窗口同步；同步保留既有行节点、滚动位置和列宽，并防止旧异步响应覆盖新操作。
- 手动寻址的状态查询不会扫描或申请权限。用户开始扫描或点击授权后才执行对应动作；每个页面的修改操作携带单调序号，迟到请求不可越过取消水位，旧页面关闭只取消自己拥有的任务。
- 宿主权限助手与后台使用同一可执行文件，通过认证的本机管道授予只读进程句柄；不再分发第二套寻址 UI。
- 日志继续使用现有错误码、结构化诊断、跨会话按时间清理与 300MB FIFO 上限。资源内容库与日志目录分开管理。

## 采集来源与功能引擎

主界面统一切换 PC 或模拟器，状态由 `captureEngines.source` 发布。功能引擎分别管理启停和启动偏好，并根据全局来源使用对应的采集实现。

卫戍引擎开启时，PC 默认使用安全模式（本机 Npcap）。PC 增强模式通过已授权的客户端只读采集获取场景和战报，可在通用引擎关闭时独立运行。模拟器支持包内 tcpdump、内置抓包器和安全模式。两个平台分别保存偏好，切回时恢复各自的选择。两端共用卫戍对局状态和报告接口。关闭卫戍引擎时停止其采集，主界面仍显示所选来源的连接状态。

## 通用采集的两种来源

| 模拟器采集域 | 寻址与读取 | 发布主题 |
| --- | --- | --- |
| 战斗时钟与生命周期 | `GuestBattleClock` 经 ADB 连接设备端 `memsrv v5`，校验 `Torappu.Battle.BattleController` 类型。`static_fields + 0x14` 读取逻辑帧，`+ 0x18` 读取 Q32.32 战斗时间。关卡生命周期用于拒绝已退出战局的时钟。 | `battle` 的时钟字段 |
| 敌我与战斗状态 | 通过当前 `BattleController` 的 `Scheduler` 和 `UnitManager` 找固定出怪计划、动态敌人和干员。按字段策略读取身份、生命/护盾、属性、坐标和路径、技能、Buff、状态和伤害等数据。共享采集按逻辑帧和对象身份校验，重型详情按需更新。 | `battle` 的状态字段、`enemies`、`characters`、`enemy_pathing`、`enemy_detail`、`character_detail`、`quality` |
| 关卡、地图与资源 | `StageGlobalReader` 读取关卡标识、波次/片段、地图和布局、计数和资源，再由 `StageGlobalStateService` 汇总当前来源帧。 | `stage_global`、`stage_map`、`stage_units` |
| 操作、代理与随机数 | 操作链定位 `BattleLogger` 和关卡元数据，记录部署、撤退、技能及代理作战；随机数链分别绑定战斗和表现引擎，读取游标、消耗记录并生成预测。 | `stage`、`deploy`、`rng` |

偏移的单位是字节。更新流程从对应平台的 `dump.cs` 提取类字段位置，输出到 `game_data/offsets/`。运行时从已核验的对象指针加上对应字段偏移，按原始类型解码。指针字段先读指针，再按目标结构的偏移继续读取。设备端批量读取可在同一轮校验逻辑帧及对象身份。`WebSocketApi` 把样本投影为 JSON 并附加 `sessionId`、`sourceFrame`、`policyGeneration` 和字段采集状态，供本地 HTTP/SSE 与对外 WebSocket 使用。可配置的字段、公开路径及依赖见 `GET /api/policy` 和 `backend/app/field_policy.py`。

「切换至PC端」为各功能引擎选择 Windows 采集来源。通用引擎按启动偏好初始化，PC 和模拟器各自记住本次运行期间的启停状态。PC 通用关闭时停止通用时钟、战斗和肉鸽局外采集。卫戍增强仍使用共享连接，卫戍安全模式由协议采集独立运行。后台先尝试打开 `Arknights.exe` 的只读句柄。权限不足时，首次同意 Windows 授权后，后台通过已认证的本机命名管道向助手请求只读句柄。授权绑定工具包后台进程和所选 PC 游戏的映像路径，重复扫描、切换采集源和同路径下游戏进程重启可复用。切回模拟器释放正在采集的 PC 句柄，退出工具包时断开管道并结束助手。

现有 PC 定位点对应 `2.8.01` 的二进制指纹。`PcBattleReader` 检查安装包和 `pc_x64` 偏移包的一致性，从 `GameAssembly.dll` 的类型指针定位静态时钟和当前战斗实例。对外时钟使用与模拟器同口径的 Q32.32 值。PC 操作时间匹配将实测 `gameTime` 转为与 `LogItem.timestamp` 相同的单精度，与同次采集的逻辑帧一起缓存。客户端的另一条浮点时钟继续参与采样校验。发布前复核时钟、关卡对象和实例身份。读取失败、离开关卡或切换来源会清除对应实时值。

`PcDomainReader` 复用字段策略、路线、波次、关卡计数、编队和操作日志解码。PC 与模拟器共用公开主题，记录字段的采样帧和采集状态。图鉴编号来自客户端图鉴字典，Unity 倍率和精确坐标受 Windows Unity 镜像及对象归属校验约束。敌人离场后保留最后通过帧核验的历史值，死亡或逃离原因来自观测到的结束状态。

动作阶段由已确认的状态机、Ability 和 Spine 轨道提供输入，再交给共用投影器。预测保留已确认、按规则得出的候选和条件未完全解析等不同证据等级。当前出场队列使用调度器片段起点和执行偏移，未来配置或条件分支只有等待条件。所选实体详情按字段策略采集天赋、动态能力、模组、攻击范围和全局 Buff，敌方特殊护盾规则来自 Buff 黑板。伤害归因复用模拟器的累计值对账，未归属伤害默认关闭，启用后只处理通过帧和字段验证的样本。

## 发布与回退

Windows 上执行 `npm run make`，输出桌面 ZIP 及 SHA256 发行清单。构建需 Python/PyInstaller、Rust/MSVC 和 memsrv 构建工具；已核验的 sidecar 可由 `BREEZE_BACKEND_BUNDLE` 显式提供。生产包包含 Electron 宿主、编译 UI、核心/插件资源、无界面 Python 后台和卫戍引擎，运行时不依赖系统 Python 或 Rust。

发布门禁检查源码在构建期间未变化、当前源码与已构建产物哈希一致、所有窗口入口齐全、资源与游戏数据清单匹配、目标资源目录没有残留文件，并排除开发机 ADB 配置和测试缓存。

整合前的最小分支备份保存在仓库外 `artifacts/timeline-backups/timeline-before-unification-20261127-222633.zip`，17,004,382 字节，SHA256：`c0081a079927be33e76947a64e253e4e8c10f25052f9df70099227e309790e99`。它保存相对于本地 main `5734c30bf54780056ff758505380322c0cf519fe` 的 312 个变更文件、删除清单、逐文件校验与还原说明，依赖该基线 Git 对象，不能替代完整仓库历史备份。

旧 `webui/`、`frontend/`、预览目录、后台静态副本、重复桌面资源和旧平铺宿主源码已移出工作树，保留在同一备份目录的 `retired-frontends-20261128/`，供过渡核对。历史文档和来源清单可保留旧路径作出处记录，不是运行依赖。

## 验证原则

本次结构、源码/资源对备份、程序功能验收和两轮 review 结论见 [整合核验记录](ELECTRON_UNIFICATION_ACCEPTANCE.md)，逐文件归属见 [迁移清单](FRONTEND_MIGRATION_MAP.json)。

自动验收使用隔离数据目录、已有离线记录和合成状态。覆盖资源字节、构建图、插件生命周期、取消竞态、权限助手只读句柄交接、窗口角色隔离，以及浏览器/Electron 多 DPI 的页面与刷新表现。真实 UAC、模拟器和联机对局仍需用户实测；不能用离线验收声称这些已经验证。
