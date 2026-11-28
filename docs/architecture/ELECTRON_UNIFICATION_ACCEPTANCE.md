# Electron 整合核验记录

本记录对应本次前端整合及新增宿主适配。未提交或推送 Git，未重启用户正在使用的工具包，未读取游戏或触发真实 UAC。

## 最终结构

```text
package.json / package-lock.json          一个工作区、一个前端依赖锁
desktop/
  src/main/                              Electron 窗口、后台进程、IPC、日志
  src/preload/                           宿主能力边界
  src/renderer/
    app/                                 工作台及插件宿主
    features/{general,garrison,timeline,logs,addressing}/
    shared/{api,components,data,map,resources,theme}/
    addressing/ / enemy-mini/ / timeline-tool/   窗口入口
  scripts/ / test/                        构建、门禁与验收
plugins/breeze/{src,resources,test}/       小微风独立插件
resources/{catalog.json,sources.json,images,metadata}/
backend/app/{runtime,models,services,errors}/
game_data/ / tools/                       原有数据和采集工具
```

`webui/`、`frontend/`、`timeline-frontend-preview/`、`backend/app/static/`、`desktop/assets/`、旧平铺 Electron 源码及重复依赖锁已退出工作树。旧根图标及寻址 UI spec 也已归档；后台构建图标改为集中资源中的同字节文件。旧文件位于仓库外的 `artifacts/timeline-backups/retired-frontends-20261128/`，不进入发行包。

148 个入口、renderer、插件、后台 runtime/models 源码文件已核验 Git 跟踪；3,084 个核心/插件资源及元数据文件的工作树原始字节与暂存区 blob 一致。资源使用 `-text` 防止 Git 检出转换换行。测试实际执行了 `core.autocrlf=true` 下的 add/checkout，覆盖 SVG LF 和许可证 CRLF；原上游许可证及挂件格式保留，不做无关格式重写。

## 备份与源码对照

原增量 ZIP 大小 **17,004,382 字节**，SHA256：`c0081a079927be33e76947a64e253e4e8c10f25052f9df70099227e309790e99`。原包未改写，CRC 再核验通过。

该包依赖本地 main `5734c30bf54780056ff758505380322c0cf519fe`，保存备份时 HEAD `4d3c11a6f5163252d2bc606b6f3a9f8720e00f10` 上的 312 个变更文件及还原清单。它没有包含旧发行 EXE，因此程序对照采用源码归属、功能、页面和打包资源验证，不声称新旧 EXE 二进制相同。

原 ignore 排除了 4 份本机可选音效，现从同盘归档原件补入 **16,024 字节**的 `timeline-before-unification-optional-audio-20261128.zip`，带逐文件清单和恢复说明。SHA256：`6e1ef0c67e1a9a8d479c4e063a37605faab1e95d6d5177a3aa82f081895a7fe3`。四份原件、补包、插件文件与资源清单逐字节一致。

| 对照范围 | 结果 |
| --- | --- |
| 旧前端 104 份文件 | 全部有新归属，136 条路径映射目标存在；无遗漏 |
| 原件认证 | ZIP overlay 84 份、基线 Git 20 份；Git 的 CRLF/LF 差异单列 |
| 源文件变化 | 16 份字节一致、40 份仅换行、31 份仅导入/资源路径变化；其余 17 份逐项解释 |
| Vue 8 个源文件 | 7 份仅换行；App.vue 只将版本导入对齐为统一桌面版本 3.6.4，保留脚本、模板和样式 |
| 37 个采集 worker 方法 | 36 个完整 AST 一致；唯一差异为扫描日志转入统一诊断入口 |
| 字段策略 | 完整 AST 一致 |
| memcore / enemy_reader / frame_metrics | 与备份逐字节一致 |
| 核心及插件媒体 | 3,061 份核心媒体和 15 份插件媒体逐份核对；原可选音频缺口由补包补齐 |

有意新增适配包括：插件宿主注入及卸载、集中资源索引、跨窗口列偏好、Electron 寻址/敌人迷你窗口、只读权限助手、取消顺序与窗口退出清理。没有用减少采集字段、降低身份校验或旧值冒充当前值换取整合后的性能。

永久归属和差异清单见 [FRONTEND_MIGRATION_MAP.json](FRONTEND_MIGRATION_MAP.json)。离线逐方法、资源及逐文件证据位于 `.cache/frontend-unification/` 的 `backup-source-comparison.json`、`frontend-source-comparison.json`、`resource-final-review.json` 和 `final-inventory.json`。

## 功能与程序验收

| 范围 | 验证 |
| --- | --- |
| 通用/卫戍、设置、日志、时钟、工作台 | 100%/125%/150% DPI，浏览器与 Electron 共 42 张同宿主前后对照通过 1% 门槛；最大变化 0.2387% |
| 高 DPI 截图 | 保留原证据，统一水平滚动后重采受影响四对；视口及表格几何一致，未放宽门槛 |
| 刷新性能 | 工作台反馈 P95≤100ms、时钟接收到 DOM P95≤50ms、表格更新/布局 P95≤8ms，均通过 |
| 战报及操作记录 | 上游模块流回放、漏怪/协防、退出/阵亡、14/15 回合、伤害来源、展开收起、换局与列宽稳定检查通过 |
| 地图、气泡与光效 | 控件、地块详情、气泡进入退出、遮挡、流星尾部、贡献波形及标题光效分组检查通过 |
| 敌人迷你窗口 | 同源投影，无额外 SSE；表格排序同步不换行节点、不丢滚动/列宽；透明背景与文字分离 |
| 寻址与权限 | 只读查询不扫描；取消水位、迟到响应、旧页面关闭、跨页所有权和退出清理通过；真实本机管道仅对测试 Python 自身交接只读句柄 |
| 原有后台 | 全套 820 通过、1 项符号链接权限跳过；另增补的资源检出回归所在分组 6 项全过 |
| 前端/插件/构建基础验证 | 144 项通过；实际浏览器无 JS/HTTP 错误，时钟/modules 各一条订阅 |
| 发行包 | 在 D 盘隔离目录解压，两次启动不依赖系统 Python；排轴打开、时钟布局恢复、缩放/最大化覆盖与后台退出通过 |

发行包版本 **3.6.4**，大小 **254,702,145 字节**，SHA256：`4cf183bf1eb444f650067434100077ee615ac8c23bbfa6a3b4d61bca464da112`。ZIP CRC、发行清单、编译 UI、核心/插件资源及游戏数据校验通过；未夹带旧前端副本、Qt/Tk 显示层或开发机 ADB 配置。首次/再次启动在本机隔离验收中为 3,354ms / 1,149ms，仅代表本次环境。

日志继续执行跨会话按时间清理和 300MB FIFO 配额；用户上传图库保留原 ID/排序/绑定，支持移动整个目录后不重复迁移，并保留旧库。

## Review 与复核

按 ECC 的编码、错误处理、验证及独立审查要求完成两轮 review；发现问题自行修复后再由另一 reviewer 复核。已修复：

- 遗漏的 61 张策略头像、静态资源最终路径检查、发布入口/残留文件与过期构建检查。
- 资源库迁移标识随安装路径变化而重复导入，以及跨窗口列偏好初始化/并发响应竞态。
- 手动寻址旧请求越过取消、旧页面关闭误停新页面任务、查询占用时丢取消及迟到响应复活界面。
- 私有管道的分帧及背压、迷你窗口退出未等待最后设置写入、清理重入。
- 快捷键和托盘同时失败后无法解锁，以及显示事件误清理快捷键可用状态。
- Git 对原始文本资源的换行转换；新增图标默认路径仍引用旧分散文件的问题。

上述范围复核无未解决的 P1/P2。原生 Windows 置顶 getter 在当前环境读回不稳定；已核验设置请求和恢复逻辑，未宣称实际桌面置顶得到验证。真实全局鼠标 hook、真实 UAC、模拟器和新联机对局仍需实测。原有另一战区/四人全棋子明细的可观测数据边界没有因这次 UI 整合改变。
