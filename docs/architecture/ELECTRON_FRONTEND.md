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

## 资源和插件边界

核心图片统一由 `resources/catalog.json` 管理，以资源标识和稳定 URL 加载。插件图片与字体保留在 `plugins/breeze/resources/`，核心主题不反向引用插件私有资源。生产包中两类资源各一份，分别位于 `resources/art/` 和 `resources/plugins/breeze/resources/`，由后台同源提供。

用户上传图片进入可写数据目录 `data/art/`，以内容哈希管理文件、缩略图及引用；插件布局和绑定位于 `data/plugins/breeze/`。旧图片库按稳定迁移标识导入，保留原资源 ID、排序与绑定。旧库不会在迁移时删除。迁移记录不依赖工具包安装绝对路径，移动整个目录不会重复导入。

插件通过注入的宿主能力访问设置、诊断、窗口及资源，导入模块不会自动创建 DOM。mount/unmount 管理事件、订阅、定时器与样式；插件不自行建立重复的时钟采集连接。

## 功能和通信边界

- 主窗口继续消费原有 HTTP/SSE/WS 合同，字段来源帧、会话、采集开关和失败恢复语义保留。
- 通用敌人迷你窗口使用同源 BroadcastChannel 接收主窗口投影；没有接收窗口时不构造传输快照。锁定后的滚轮/右键由后台只读输入桥转送，HWND、父进程、区域、DPI 与配置代际均校验。
- 表格列偏好跨窗口同步；同步保留既有行节点、滚动位置和列宽，并防止旧异步响应覆盖新操作。
- 手动寻址的状态查询不会扫描或申请权限。用户开始扫描或点击授权后才执行对应动作；每个页面的修改操作携带单调序号，迟到请求不可越过取消水位，旧页面关闭只取消自己拥有的任务。
- 宿主权限助手与后台使用同一可执行文件，通过认证的本机管道授予只读进程句柄；不再分发第二套寻址 UI。
- 日志继续使用现有错误码、结构化诊断、跨会话按时间清理与 300MB FIFO 上限。资源内容库与日志目录分开管理。

## 发布与回退

Windows 上执行 `npm run make`，输出桌面 ZIP 及 SHA256 发行清单。构建需 Python/PyInstaller、Rust/MSVC 和 memsrv 构建工具；已核验的 sidecar 可由 `BREEZE_BACKEND_BUNDLE` 显式提供。生产包包含 Electron 宿主、编译 UI、核心/插件资源、无界面 Python 后台和卫戍引擎，运行时不依赖系统 Python 或 Rust。

发布门禁检查源码在构建期间未变化、当前源码与已构建产物哈希一致、所有窗口入口齐全、资源与游戏数据清单匹配、目标资源目录没有残留文件，并排除开发机 ADB 配置和测试缓存。

整合前的最小分支备份保存在仓库外 `artifacts/timeline-backups/timeline-before-unification-20261127-222633.zip`，17,004,382 字节，SHA256：`c0081a079927be33e76947a64e253e4e8c10f25052f9df70099227e309790e99`。它保存相对于本地 main `5734c30bf54780056ff758505380322c0cf519fe` 的 312 个变更文件、删除清单、逐文件校验与还原说明，依赖该基线 Git 对象，不能替代完整仓库历史备份。

旧 `webui/`、`frontend/`、预览目录、后台静态副本、重复桌面资源和旧平铺宿主源码已移出工作树，保留在同一备份目录的 `retired-frontends-20261128/`，供过渡核对。历史文档和来源清单可保留旧路径作出处记录，不是运行依赖。

## 验证原则

本次结构、源码/资源对备份、程序功能验收和两轮 review 结论见 [整合核验记录](ELECTRON_UNIFICATION_ACCEPTANCE.md)，逐文件归属见 [迁移清单](FRONTEND_MIGRATION_MAP.json)。

自动验收使用隔离数据目录、已有离线记录和合成状态。覆盖资源字节、构建图、插件生命周期、取消竞态、权限助手只读句柄交接、窗口角色隔离，以及浏览器/Electron 多 DPI 的页面与刷新表现。真实 UAC、模拟器和联机对局仍需用户实测；不能用离线验收声称这些已经验证。
