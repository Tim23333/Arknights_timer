> ArkSim V2 最新暂停与跨电脑接手说明：[2026-10-07完整交接](Ark_emulator/HANDOFF_20261007.md)。参考数据和冻结候选已打包进Git，环境/还原入口为 `Ark_emulator/Setup-Portable.ps1`。

# 微风的工具包

明日方舟游戏数据实时显示工具集：通过内存读取，实时显示**游戏时间、逻辑帧数、倍速状态、场上所有敌人的名称/血量/属性/坐标/技能CD、战斗随机数序列（已消耗+未来预测）**，并附带游戏数据解析与服务器接口逆向文档。

第一次使用请阅读：[新手使用教程](docs/新手使用教程.md)。
交流群：1091217913
## Windows 桌面版

解压完整的 Windows x64 ZIP，在可写目录打开「微风的工具包.exe」。Electron 是唯一正式前端，通用、卫戍、排轴、日志和寻址窗口使用同一套源码与构建。原有采集与 WebSocket 客户端继续使用；小微风插件保持独立。旧浏览器桌宠布局可通过「其他设置 → 桌宠布局迁移」导出后导入。

[统一结构、资源与构建说明](docs/architecture/ELECTRON_FRONTEND.md) · [桌面验收记录](docs/webui/ELECTRON_ACCEPTANCE.md)

### 明日方舟 PC 版

在主页面点击「切换至PC端」，进入 PC 客户端的战斗关卡。Windows 弹出只读授权时，请确认一次，工具包将在本次运行期间复用授权。

**支持PC版，使用前请卸载三角洲&无畏契约的内核级ACE。** [v4.0.0 更新公告](docs/RELEASE_NOTES_v4.0.0.md)

## 原有后端与采集功能（backend/）

Electron 宿主管理的无界面 Python 后台提供以下采集能力：

- **时间/帧数卡片**：实时读取游戏内置时间（float）与逻辑帧数（uint32），经内嵌寻址工具一次性定位地址后秒级启动
- **敌人实时监控**：进关卡后点「开始扫描」定位当前 `BattleController` 并读取关卡完整固定出怪序列（通常约 20-40 秒，场上尚无敌人也可用；结果缓存），随后准实时展示所有敌人的：
  - 名称 / 编号 / 敌人 ID
  - 血量（进度条 + 数值）、攻击 / 防御 / 法抗 / 移速 / 攻速
  - 地图坐标，以及“未出场 / 场上 / 已离场”生命周期；死亡和漏怪均归为已离场
  - 技能 CD（剩余/总冷却，如浮士德「SummonBallis 11.4/15s」）
  - 战斗状态、倍速、战斗时间
  - 固定敌人从开局起按预定出场顺序显示；条件分支/召唤等动态敌人首次出现后追加
  - 当前调度片段内显示精确“距离出场”游戏秒数；死亡转换/技能召唤等不可计时项显示触发条件
  - “离场敌方不显示”默认勾选，取消后可回看已离场敌人的最后一帧数据
  - 模拟器模式按 60 Hz 调度敌我运行时字段读取，使用逻辑帧前后校验
  - GUI 只消费最新完整快照并按值变化增量重绘；状态栏显示实际 Hz、完整帧耗时、batch/读取数和 I/O 耗时
- **随机数追踪**：进关卡后点「扫描随机数」一次性定位两条随机数引擎（首次约 15-30 秒，地址缓存后秒级），随后同时展示战斗随机 `randomImp` 与表现随机 `randomTrivial`：
  - 两条序列各自显示最近消耗（序号/值/原始值）和未来预测（个数统一设置 1-500，默认 30）
  - 两条序列各自显示游标位置、累计消耗与消耗速率
- **全局操作记录**：进关卡后点「扫描操作记录」定位 BattleLogger（快速路径约 20 秒，完整堆扫描约 1-2 分钟），随后准实时展示每一次 部署/撤退/技能 操作：
  - 战斗时间、操作类型、干员名、朝向、地图格子坐标
  - 代理作战（PRTS）直接显示完整代理序列（静态）
  - 支持一键导出 JSON（与 ak_live_log 同格式）
- **内嵌寻址工具**：点击即自动提取运行，无需安装 Python
- **WebSocket 推送**：游戏数据实时推送给外部客户端
- 窗口置顶、管理员权限自动提权

## 战斗模拟器（Ark_emulator/）

当前开发底座为独立 **V2 `ark_sim`**。干员、敌人、技能、Buff 和状态机由内容定义组合，
数值通过可替换的表达式、计算图和算法提供器执行；按关卡收集依赖并逐步验证。

- **入口**：`Compiler` / `Engine` Python API，以及 `validate`、`explain`、`preview`、`run`、`replay` CLI。
- **自定义**：任意单位 ID、属性与资源、组合技能、局部规则和整条计算管线。
- **验收**：2026-10-02 的 332 项 V2 测试通过；0-1 夜刀与克洛丝模型 11 击杀、零漏怪，检查点续跑与完整事件回放一致。
- **准确性范围**：当前是模型验证，真实客户端的命中帧、移动、教程和随机调用仍需校准。

**V1 `ark_emulator` 及阶段一原型已标记为历史实现，仅用于离线数据提取和代码、行为样本参考。**
旧网页、`Simulator`、`AgentEnv` 和旧测试不作为新功能入口或 V2 验收依据；后续模拟器开发统一在 V2 进行。

快速开始与用法见 [Ark_emulator/README.md](Ark_emulator/README.md)。

## 敌人监控原理（tools/enemy_health/）

通过 adb 读取 MuMu 模拟器中游戏进程（IL2CPP, arm64）的内存：

```
MuMu 模拟器 (Android arm64)
  └── 明日方舟进程
       ├── Scheduler.m_managedWaveEnemies (固定波次敌人)
       └── UnitManager.enemies (全部实时敌人，含装置/技能召唤)
            └── Enemy: m_hp / <id> / Attributes.m_cachedData
```

- **定位**：主路径在设备侧扫描当前 `BattleController` 的 Il2CppClass/对象，沿
  `BattleController → UnitManager → enemies` 取得完整实时列表（Scheduler 列表作兜底），并从
  `BattleController → LevelData.waves` 解析开局即存在的固定 SPAWN 顺序，因此不再
  依赖场上已有敌人。旧的 `enemy_` 字符串 + HP 特征全堆扫描保留为版本漂移兜底；
  地址链缓存到数据目录下的 `cache/enemy_cache.json`，经运行时校验后可复用
- **轮询**：设备侧常驻内存服务 `memsrv v5`（aarch64 静态二进制，`nc -L` +
  `adb forward` TCP 长连接），打开 `/proc/<pid>/mem` 一次后按 batch 批量 pread。
  敌我容器、实体、属性、状态、技能、Buff、伤害统计和战斗时钟全部逐采样帧读取；
  稳定指针链会合并为同一批，指针改变则当帧补读。v5 是唯一内存读取协议；
  二进制缺失、握手不符或通道异常会直接报错，不再切换到旧协议或慢速 ADB
- **单一展示层**：`tools/enemy_health` 只负责定位、读取与数据模型；敌人表格、
  列设置和详情窗口统一由 `backend` 主程序维护

## 内存寻址使用说明（时间/帧数）

### 基本原理

扫描工具通过内存中的**游戏时间**（float）来定位地址。明日方舟中 **1 费 = 1 秒**，因此费用变化可以精确对应游戏时间。

### 扫描步骤

1. 进入**普通作战0-1**（非演习作战，演习作战有概率无法扫描到准确地址）
2. 等费用涨到 **11 费半左右**暂停游戏，在寻址工具中输入：
   - Min Value: `1`
   - Max Value: `2`
   - 点击扫描
3. 继续游戏，等费用涨到 **12 费半左右**暂停，输入：
   - Min Value: `2`
   - Max Value: `3`
   - 点击扫描（筛选上一轮的候选）
4. 以此类推，每过 1 费暂停一次，范围向后推移 1 秒
5. 重复直到候选地址只剩 **1 个**，即为游戏时间的内存地址

### 扫描示例

| 费用 | Min | Max | 说明 |
|------|-----|-----|------|
| 11.5 | 1 | 2 | 第一轮，全内存扫描 |
| 12.5 | 2 | 3 | 第二轮，筛选候选 |
| 13.5 | 3 | 4 | 第三轮 |
| 14.5 | 4 | 5 | 第四轮 |
| ... | ... | ... | 直到只剩 1 个地址 |

### 倍速/暂停扫描(已废弃)

找到游戏时间地址后，可使用倍速扫描工具（`tools/speed_scanner/`）：

1. **Phase 1**：保持 1 倍速，交替点击「扫描 1 倍速」和「扫描 2 倍速」直到剩 1 个
2. **Phase 2**：点击「扫描 0/1/2」按钮，根据当前游戏状态选择：
   - 游戏暂停 → 点「扫描 0」
   - 1 倍速运行 → 点「扫描 1」
   - 2 倍速运行 → 点「扫描 2」
3. 剩余 ≤10 个时会弹出候选列表，可切换游戏状态观察值变化后手动选择

## 项目结构

当前版本数据统一保存在 `game_data/`，更新入口为根目录的
`更新游戏数据.bat`。数据目录支持 EXE 旁外置加载及手工 overrides，
具体流程见 [游戏数据维护说明](docs/game_data.md)，本次适配证据见
[2026-10-09 更新报告](docs/GAME_DATA_UPDATE_20261009.md)。

解包工具、游戏数据仓库和历史资源站点见 [外链资源索引](docs/EXTERNAL_RESOURCES.md)，其中附有查询和按需下载命令。

```
├── Ark_emulator/           # 明日方舟战斗模拟器（见 Ark_emulator/README.md）
├── backend/                # QtCore 无界面采集后台
│   ├── desktop_app.py      # 后台事件循环入口
│   ├── run.py              # 启动入口
│   ├── build_exe.py        # 一键打包脚本（自动重编 memsrv）
│   └── app/                # runtime / models / services / errors
├── desktop/                # Electron 主进程、preload、统一 renderer、构建与验收
├── plugins/breeze/         # 独立小微风插件（src / resources / test）
├── resources/              # 集中核心图片、来源与哈希清单
│
├── tools/                  # 内存读取工具
│   ├── timer/              # 游戏时间 & 逻辑帧寻址
│   ├── enemy_health/       # 敌方血量/属性实时监控 (adb + memsrv)
│   ├── ak_live_rng/        # 实时随机数追踪 (关键/表现双引擎 + 预测)
│   ├── speed_scanner/      # 倍速 & 暂停状态寻址
│   └── deploy_tracker/     # 干员部署追踪
│
├── ark_parser/             # 游戏数据解析管线（我方/敌方/生效帧）
│   ├── character/          # 我方数据（extract_character_data.py）
│   ├── enemy/              # 敌方数据（extract_enemy_data.py / build_sim_bundle.py）
│   └── extract_effect_frames.py  # 敌我动作生效帧
│
├── ark_api_docs/           # 服务端接口逆向文档
│
├── Ark_data/               # dump.cs 等逆向原始数据
│
├── data/                   # 游戏资源解包产物（base+hot）
├── docs/                   # 新手教程 / 排轴数据格式
├── damage_calculator/      # 网页版数值计算器
├── package-lock.json       # 前端工作区唯一依赖锁
├── rougelike/              # 肉鸽数据提取脚本
├── promo_assets/           # 宣传素材
├── promo_video_work/       # 宣传视频工作区
├── unpack_work/            # 解包工作目录（体积大不入库）
│
└── AssetStudio-ArknightsStudio/  # AB 包解包工具
```

## 功能概览

### 内存寻址工具（tools/timer/）

通过内存扫描定位游戏中的 `game_time`（float32）和 `frame_count`（uint32）地址。

- 多步扫描向导，逐步缩小候选地址
- 自动推送到主程序
- 支持 MuMu、雷电、夜神、BlueStacks 等模拟器

### 倍速/暂停扫描工具（tools/speed_scanner/）

扫描游戏中的倍速等级和暂停状态。

- Phase 1：扫描 `m_speedLevel`（int32），交替 1x/2x 筛选
- Phase 2：扫描 `Time.timeScale`（float），手动切换 0/1/2 筛选
- 剩余 ≤10 个候选时弹出实时值列表，支持手动选择

### 游戏数据解析（ark_parser/）

从游戏 AB 包中提取并解析数据表。

- 干员数据：属性、天赋、技能、潜能
- 技能数据：描述、blackboard 参数
- 支持 FlatBuffers 自定义格式解析

### API 接口文档（ark_api_docs/）

基于 `dump.cs` 逆向分析的游戏服务器接口文档，覆盖认证、战斗、抽卡、基建、商店等全部系统。

## 快速开始

### 环境要求

- Python 3.8+
- Windows 10/11
- 管理员权限（读取游戏内存）
- 敌人监控需要 MuMu 模拟器且 adb root 可用；程序会自动探测 adb.exe（多盘符常见路径/注册表/PATH/ANDROID_HOME）。也可随时点击主页面顶部「选择 ADB」：除 adb.exe 外，还会列出设备地址（如 `127.0.0.1:16384`），应选择与 MAA“连接地址”相同的目标；敌人、随机数和操作记录扫描统一使用这组配置。MAA 能截图只代表普通 ADB 可用，读取 `/proc/<pid>/mem` 仍必须在 MuMu 设置中开启 Root 并重启模拟器

### 安装依赖

```bash
pip install -r backend/requirements.txt
npm ci
```

### 启动主程序

```bash
npm start
```

### 运行敌人扫描诊断（命令行）

```bash
python -m tools.enemy_health --once
```

### 启动内存寻址工具

```bash
# 在工作台点击「自动寻址」或「旧版寻址工具」，均由 Electron 打开。
```

### 解析游戏数据

```bash
cd ark_parser

# 批量提取干员数据
python parse_characters.py

# 批量提取技能数据
python parse_skill_table.py

# 深度解析单个干员
python deep_parse.py char_1045_svash2
```

## 打包为 exe

```bash
npm run make
```

输出：
- `desktop/out/make/zip/win32/x64/微风的工具包-win32-x64-<版本>.zip` — 完整桌面发行包

Windows 安装向导从上述 ZIP 构建。在安装了 Inno Setup 6.6 的构建机上运行 `npm run make:installer`。`ISCC.exe` 可放在 PATH 中，或通过 `BREEZE_ISCC` 指定完整路径。安装程序输出到 `desktop/out/make/setup/win32/x64/standard/`。

安装向导提供可选的 Npcap 驱动安装。它优先识别已有驱动，也支持选择用户从官网下载的原厂安装文件。安装工具包和卸载工具包均可独立于驱动进行。分发者已取得覆盖本产品的许可时，构建前设置 `BREEZE_NPCAP_REDIST_INSTALLER` 指向获准分发的原厂 EXE，生成的内嵌版位于同级 `bundled/` 目录。安装器中文语言文件来自 [Inno Setup 6.6.1](https://github.com/jrsoftware/issrc/blob/is-6_6_1/Files/Languages/Unofficial/ChineseSimplified.isl)。

本机验收内嵌安装流程时，将 `BREEZE_NPCAP_LOCAL_INSTALLER` 设为原厂 EXE 的路径，运行 `npm run make:installer -- --local-npcap`。安装包和 SHA-256 清单位于 `.cache/npcap-installer/local/`。安装时勾选 Npcap 即可运行包内的原厂向导。系统已有驱动时默认跳过，卸载工具包时保留系统驱动。

在主界面选择 PC 端或模拟器，再在「运行设置 → 采集引擎」开启卫戍引擎。PC 端默认使用安全模式，通过本机 Npcap 采集对局。增强模式使用已授权的 PC 只读采集获取战报和本局场景，场景同步状态可在运维指标中查看。模拟器可选择 tcpdump、内置抓包器或安全模式。两个平台分别记住上次的选择。建议在进入对局前开启卫戍引擎，以便记录从第一回合起的状态。

打包详情见 [backend/README_BUILD.md](backend/README_BUILD.md)。

## 游戏更新后如何同步更新模拟器

明日方舟数据分两层：**基础包**（大版本，随安装/重装更新）与**热更包**
（每次热更新下载，覆盖同名表）。模拟器同步 = 重新解包 base+hot → 重建解析
JSON → 更新 V2 关卡内容包 → 验证该关卡依赖与模型。V1 目录中的提取产物可作为离线输入，
新增机制与算法统一在 `ark_sim` 和 V2 内容包中实现。步骤：

### 1. 解包数据表（exportRaw，base 与 hot 各跑一遍）

```bash
CLI="AssetStudio-ArknightsStudio/AssetStudioCLI/bin/Release/net8.0/ArknightsStudioCLI.exe"
"$CLI" "<游戏>\Arknights_Data\StreamingAssets\AB\Windows\anon" \
       -t textAsset -m exportRaw -g none -o data/anon/base_<日期>
"$CLI" "<游戏>\Arknights_Data\PersistentData\Bundles\anon" \
       -t textAsset -m exportRaw -g none -o data/anon/zz_hot_<日期>
```

> `data/anon/` 目录按名排序、**后扫到的覆盖先扫到的**，因此 base 目录名以
> `base_` 开头、hot 以 `zz_hot_` 开头，保证热更表生效。

### 2. 提取数据表

```bash
python extract_tables.py        # -> data/tables/*.bin（26 张表）
```

### 3. 重建解析 JSON

```bash
cd ark_parser/character
python extract_character_data.py   # characters/skills/devices/battle_equip/uniequip

cd ../enemy
python extract_enemy_data.py       # enemy_database/stage_enemy_usage/levels 等
python build_sim_bundle.py         # stage_sim_bundle.json（模拟器关卡 bundle）
```

### 4. 更新离线提取产物与 V2 内容包

下表为历史数据提取产物及生成脚本，可继续作为离线转换输入；其存放在 V1 目录不表示 V2 依赖旧运行时：

| 模拟器数据文件 | 生成来源 |
|---|---|
| `Ark_emulator/ark_emulator/data_buff_templates.json` | `unpack_work/buff_table_scan/parse_buff_templates.py` |
| `Ark_emulator/ark_emulator/data_enemy_prefab_catalog_current.json` | `ark_parser/enemy/extract_prefab_skills.py`（enm_pfb 导出） |
| `Ark_emulator/ark_emulator/data_level_assets_index.json` | 关卡资产解包（`unpack_work/level_assets*`） |
| `Ark_emulator/ark_emulator/data_env_systems.json` | `[uc]envsystems` AB 的 UnityPy typetree 导出 |
| `Ark_emulator/ark_emulator/data_projectile_speeds.json` 等 | 弹道/Spine 事件提取脚本 |

新内容转换为 `Ark_emulator/packages/` 下的 V2 定义，保留数据来源摘要与校准状态。
首关内容为 `packages/ark_content/level_main_00_01.json`，创作和导入边界见
[V2 作者指南](Ark_emulator/docs/V2_AUTHORING.md)。

### 5. 验证 V2 内容与底座

```bash
cd Ark_emulator
python -m ark_sim validate packages/ark_content/level_main_00_01.json
python -m pytest tests_v2 -q
python tools/verify_v2_baseline.py
```

按关卡检查实际引用的技能、Buff、状态机与数值契约，保存运行、回放与客户端对照证据。
新机制在 V2 的内容、规则或领域模块中实现。V1 的扫描工具与覆盖数字属于历史参考，
不能替代 V2 能力预检与当前验收。

### 6. 内存工具偏移更新（可选，结构变化时）

```bash
python -m tools.enemy_health.update_from_unpack --assets <热更解包目录>
```

重建 `generated_offsets.json` 与敌人名称库 `enemy_names.json`；桌面程序的
内存地址链若漂移，按 `tools/enemy_health` 的定位流程重新扫描。

### 常见问题

- **表没变化但关卡打不开**：检查 `data/anon` 目录名排序（hot 必须
  `zz_hot_*` 在 base 之后），并重跑 `extract_tables.py`。
- **新活动关卡缺失**：活动数据未下载时客户端无对应表，需先进游戏下载该
  活动资源再解包（参考覆潮之下 OD-8 的处理）。
- **新关卡缺少模拟能力**：根据 V2 编译器报告的实际依赖补内容、规则或领域原语，
  再补独立预期与关卡验收；历史 V1 handler 仅用于查阅行为与提取数据。

## WebSocket 接口

主程序默认在本机 `127.0.0.1:8765` 提供版本化 WebSocket 服务。可在「更多自定义选项」单独关闭；关闭后不保留监听端口或后台服务线程。

- 游戏数据：`ws://127.0.0.1:8765/v1/game`
- 运维状态：`ws://127.0.0.1:8765/v1/ops`

游戏端点连接后按需订阅主题和频率，而不是接收无差别推送：

```json
{
  "type": "subscribe",
  "topics": {
    "battle": {"rateHz": 20},
    "enemies": {"rateHz": 10},
    "enemy_detail": {"scope": "all", "rateHz": 60}
  }
}
```

服务端消息均含 `type`、`schemaVersion`、`sessionId`、`sequence`、`emittedAt` 和 `data`。可订阅 `battle`、`stage`、`enemies`、`characters`、`enemy_detail`、`character_detail`、`deploy`、`rng` 与 `quality`。详情数据由共享采样缓存生成，所有客户端复用同一份读取结果；60Hz 是可请求的协议发送上限，实际频率会受数据读取质量约束。`scope: selected` 只采样指定业务 ID；`scope: all` 的重型全场详情内存采样上限为 5Hz，并可按订阅频率发送最新缓存。

连接地址与简要示例也可在程序右上角「接口说明」查看。

## 技术栈

| 组件 | 技术 |
|------|------|
| 桌面端 | Python + PySide6 |
| Web 服务 | FastAPI + WebSocket |
| 内存读取 | pymem（模拟器进程）/ adb + memsrv（设备侧服务, zig cc 交叉编译 aarch64） |
| 扫描加速 | numpy + 堆快照落盘复用 |
| 数据解析 | FlatBuffers (自定义变体) |
| 打包 | PyInstaller |

## 许可证

[MIT License](LICENSE)
