# Tomimi 地图模拟器迁移核验

## 补迁复核

- 已补接萨卡兹、沉沦者的离线默认藏品，以及萨卡兹紧急作战藏品和两张 Boss 图的分阶段时间线。实况和已保存的条件仍使用各自的明确输入。
- 上游代码有「不容拒绝」在紧急作战时附加「终结的实相」的条件。锁定关卡资源只有普通作战，复核覆盖普通作战的分阶段时间线。
- 已补接自选随机组候选卡、召唤分支页眉与分段说明、召唤模式敌人数、末波清敌提示、进度悬停时间、结束蒙层、路障卡面与冷却环，以及普通、紧急和沉沦者的作战图标。控件沿用工具包纸张色主题。
- 重建并校验内置资源快照 `88f9ffc38b472d5efef7fdaeabb79e6372d7a1d3ecfa07af20d20b66b0bd62c5`。全量重复核对 474 个六主题普通配置、253 个紧急配置和 8 个附带配置。「建制」仍报告两条上游敌人定义缺失。逐帧回归覆盖六主题代表关卡。
- 修复画像目录与快照校验值不匹配，复核「熄日」六张预告画像可下载和解码。上游缺项继续使用下表记录。

## 补迁前的核验记录

核验日期 2026-12-09。Tomimi 基线为工具包锁定的 `caef12ff68ec7e4825c258748dda07db3ec9bca3`，工具包基线为本地 `main` 的 `9512cc92ba8b80d96c05a8c277b058a615ddc650` 加当前工作树。实际使用的离线资源快照为 `f932461e79d43833869f6bed84369128750d2efd0a24b28ef3e1078e6ed8546f`。

范围为播放器入口及其设置、随机组、HUD、进度、出怪顺序、额外召唤和被这些功能直接读取的六主题资源。装置图鉴、属性加成确认、关卡页下方的敌人数量汇总和敌人手册属于关卡页的独立面板，沿用此前暂缓的范围。 [Tomimi 播放器入口](https://github.com/tanch-p/tomimi-dev/blob/caef12ff68ec7e4825c258748dda07db3ec9bca3/src/lib/components/StageSimulator/index.svelte) · [原版关卡组件边界](https://github.com/tanch-p/tomimi-dev/blob/caef12ff68ec7e4825c258748dda07db3ec9bca3/src/lib/components/StageSharedContainer.svelte)

## 功能核验

| 通用组件 | 已接入的功能 | 仍有差异 |
| --- | --- | --- |
| 演算配置 | 普通波次／额外召唤、普通／紧急作战、主题选项、预定义随机组、敌人数、排列、奖励敌人、自选随机组均有入口。 | 萨卡兹和沉沦者有原版关卡自动启用条件漏接。原版默认展开演算面板的设置由工具包自己的面板管理接管。 |
| 自选随机组 | 按波次和片段分组，可选组合，有权重和敌人数量。 | 工具包使用下拉和当前选择的图标。原版会把所有候选并排展示，每组都可直接看到组成、数量、权重和空选项，包含只有一个候选的组。 |
| 显示与镜头 | 攻击范围、待机倒数、移速图标、出怪顺序、镜头锁定、缩放、调整尺寸及特殊地图阶段切换均已接通。 | 原作战按钮图标、显示开关的图标未完全接入。特殊地图的切换功能存在，缺少相应的时间线定位。 |
| 播放与 HUD | 播放／暂停、重新演算、1／2／4 倍速、波次时钟、费用、路障余量与冷却、键盘放置及移除已接通。 | 额外召唤模式当前隐藏全图敌人数。路障显示通用 Token 图标和整秒冷却，原版使用路障卡面、冷却环和小数秒。原版的播放结束蒙层未接入。 |
| 进度条 | 鼠标、触摸和键盘走原生范围控件，支持进度恢复、敌人标记点击、取消和有界检查点。 | 原版鼠标悬停时显示指针所指的时间；工具包当前展示已播放时间，单个敌人标记有提示。 |
| 出怪顺序 | 敌人和装置出场、数量、时间、等待规则、当前项及滚动跟随已接通。 | 缺少萨卡兹两张多阶段 Boss 图的原版分段滚动规则；额外召唤的左侧时间线缺所选分支名与编号页眉。原版在有出怪的末波也显示清敌结束提示。 |
| 额外召唤列表 | 分组、可展开分支、阶段编号、单段直接执行、选中状态、实体与装置生成已接通。 | 可展开分支说明使用文本显示；原版支持解析描述里的富文本。当前已核对的分支说明数据可以阅读，属于表现差异。 |
| 加载、画布与舞台运行 | 载入提示、离线模型、地图、路径、点击单位、镜头交互、路障放置与撤回、随机装置、播放恢复均有对应入口或播放实现。 | 还存在下文所列上游动作、模型及仅静态地图变体的资源边界。源代码保留原版阶段规则中主动关闭离线进度预计算的关卡。 |

组件依据 [演算设置](https://github.com/tanch-p/tomimi-dev/blob/caef12ff68ec7e4825c258748dda07db3ec9bca3/src/lib/components/EnemyWaves.svelte)、[随机组列表](https://github.com/tanch-p/tomimi-dev/blob/caef12ff68ec7e4825c258748dda07db3ec9bca3/src/lib/components/RandomGroupList.svelte)、[显示设置](https://github.com/tanch-p/tomimi-dev/blob/caef12ff68ec7e4825c258748dda07db3ec9bca3/src/lib/components/StageSimulator/Settings.svelte)、[HUD](https://github.com/tanch-p/tomimi-dev/blob/caef12ff68ec7e4825c258748dda07db3ec9bca3/src/lib/components/StageSimulator/Interface.svelte)、[进度条](https://github.com/tanch-p/tomimi-dev/blob/caef12ff68ec7e4825c258748dda07db3ec9bca3/src/lib/components/StageSimulator/SeekBar.svelte)、[出怪顺序](https://github.com/tanch-p/tomimi-dev/blob/caef12ff68ec7e4825c258748dda07db3ec9bca3/src/lib/components/StageSimulator/SpawnTimeView.svelte)、[召唤分支](https://github.com/tanch-p/tomimi-dev/blob/caef12ff68ec7e4825c258748dda07db3ec9bca3/src/lib/components/StageSimulator/BranchOption.svelte)。

### 会影响演算或核对结果的漏接

| 范围 | 原版条件 | 当前影响 |
| --- | --- | --- |
| 萨卡兹关卡默认藏品 | 思维矫正、魂灵朝谒自动补选「滚动先祖」，授法自动补选「阿纳萨羯磨」。 | 藏品数据已随包迁移。脱离实况直接打开关卡时，工具包的演算初始化缺原版默认选中规则，可能改变生命、移速和攻速。 |
| 萨卡兹紧急作战附带藏品 | 原版在 `ro4_b_4`、`ro4_b_4_b`、`ro4_b_5`、`ro4_b_5_b` 的紧急作战补选「阿纳萨羯磨」，不容拒绝补选「终结的实相」。 | 当前作战切换仅改变关卡变体、波次组合和相应修正，缺这组藏品联动。 |
| 沉沦者关卡默认藏品 | 灰坑在两种结局藏品均无时补选「谒日之祈」，畸症补选「怦然信标」。 | 灰坑的隐藏出怪组、畸症的敌方生命可能与同条件原版不同。实况已经实际持有或手动选择该藏品时有对应数据通路。 |
| 萨卡兹多阶段时间线 | 授法、不容拒绝按地图阶段使用独立波次偏移。 | 已迁移 `stageBehaviors.ts` 中的原版偏移表，工具包的时间线绘制和滚动仍走通用波次索引。地图阶段和实际播放仍能切换。 |

规则依据 [萨卡兹关卡入口](https://github.com/tanch-p/tomimi-dev/blob/caef12ff68ec7e4825c258748dda07db3ec9bca3/src/routes/%5Blang%3Dlang%5D/stages/%28is%29/%5Bname%3Dsarkaz_maps%5D/%2Bpage.svelte)、[紧急作战联动](https://github.com/tanch-p/tomimi-dev/blob/caef12ff68ec7e4825c258748dda07db3ec9bca3/src/lib/components/EliteToggle.svelte)、[沉沦者关卡入口](https://github.com/tanch-p/tomimi-dev/blob/caef12ff68ec7e4825c258748dda07db3ec9bca3/src/routes/%5Blang%3Dlang%5D/stages/%28is%29/%5Bname%3Dblack_maps%5D/%2Bpage.svelte)、[阶段规则](https://github.com/tanch-p/tomimi-dev/blob/caef12ff68ec7e4825c258748dda07db3ec9bca3/src/lib/components/StageSimulator/config/stageBehaviors.ts)。本地对照 [场景初始化与配置切换](../../desktop/src/renderer/features/stage-simulator/original/scenario.ts)、[时间线控件](../../desktop/src/renderer/features/stage-simulator/controls.mjs)。

## 六主题资源盘点

| 主题 | 可播放配置 | 可选紧急作战 | 手动召唤关卡配置 | 仅静态的追加变体 |
| --- | ---: | ---: | ---: | ---: |
| 傀影与猩红孤钻 | 54 | 36 | 2 | 0 |
| 水月与深蓝之树 | 60 | 37 | 41 | 0 |
| 探索者的银凇止境 | 63 | 36 | 38 | 0 |
| 萨卡兹的无终奇语 | 74 | 54 | 56 | 95 |
| 岁的界园志异 | 130 | 48 | 59 | 49 |
| 沉沦者的黑流树海 | 93 | 42 | 61 | 25 |
| 六主题合计 | 474 | 253 | 257 | 169 |
| 另附的 `recalrune` 关卡 | 8 | 0 | 2 | 0 |
| 离线包合计 | 482 | 253 | 259 | 169 |

计数单位为资源包中的可选配置。同一关卡 ID 在不同配置中可以复用。与上游树逐文件核对，466 个关卡 JSON 全部入包，464 个文件字节一致。「生百相」「喜从鼷来」仅有本地 `elite_mods` 修订，出怪和召唤数据一致。敌人、敌人技能、装置、装置技能、术语五张表以及召唤元数据也与上游版本一致。全包程序扫描核对了普通波及分支的路线索引、敌人定义、激活装置别名、肖像，以及 1024 项已记录模型的 Spine 入口、图集纹理或模型文件。169 个仅静态配置是工具包为替换图和 DLC 额外接入的版本，现有缺失名单详见 [原全主题关卡核验表](./roguelike-preview-missing-2026-12-08.md)。

### 资源缺口及归属

| 项目 | 核验结果 |
| --- | --- |
| 作战按钮原版图标 | 上游 `combat_icon.webp`、`emergency_icon.webp`、`black/icon_battle_normal.webp`、`black/icon_battle_elite.webp` 四个文件未随地图模拟器包迁移，当前按钮用文字。移速图标和路障卡面可从已有资源找到，相关入口尚未引用。 |
| 萨卡兹「建制」 | 普通和紧急配置的波次引用 `enemy_2086_skzdwx`、`enemy_2087_skzdwy`，同一上游关卡的敌人实例定义表缺对应条目。两套条件预览都返回这两条缺数值记录。当前播放遇到有效出怪指令时，实体创建会跳过找不到定义的引用。 |
| 上游缺模型和肖像 | 「战场侧面」的 `enemy_1218_bomscr_2b`、「假想对冲」的 `enemy_2068_skzirn_b` 在锁定上游树中缺原定模型及肖像。第六主题两份配置引用的 `enemy_2154_shdfb` 列入上游模型忽略名单。 |
| 上游动作没有固定装置实例 | 见下表。按固定预设查找时无匹配对象，这属于关卡配置本身的静态缺口。「险路勿近」的手动召唤已经明确显示为不可用。 |
| 非路障 Token 卡 | 部分关卡数据带其他 Token 卡，锁定上游播放器和工具包的 `SimulationSession` 都只接入 `trap_001_crate` 路障卡。其他 Token 卡属于上游玩法范围边界。 |

| 主题 | 关卡 | 缺固定放置的引用 |
| --- | --- | --- |
| 水月与深蓝之树 | 深度认知 | 普通波次 `trap_068_badbox#2` |
| 水月与深蓝之树 | 险路勿近 | 额外召唤 `trap_010_frosts#1` |
| 探索者的银凇止境 | 深寒造像 | 普通波次 `trap_050_blizzard` 的 1、2、4 号实例 |
| 探索者的银凇止境 | 黄沙幻境 | 普通波次 `trap_036_storm` 的 1–4 号实例 |
| 岁的界园志异 | 邙山镇地方志 | 普通波次 `trap_222_rgdysm#3` |
| 岁的界园志异 | 谋岁者 | 普通波次 `char_505_rcast#1` 与 `trap_226_dychss` 的 10–16 号实例 |

表中普通波次是静态别名核验结果，实际影响还取决于当前演算是否选中对应条件和动作。上游预设查找见 [GameManager](https://github.com/tanch-p/tomimi-dev/blob/caef12ff68ec7e4825c258748dda07db3ec9bca3/src/lib/components/StageSimulator/objects/GameManager.ts)。本地资源选择见 [打包器](../../tools/build_tomimi_pack.py)，缺敌人定义的诊断见 [离线预告](../../desktop/src/renderer/features/stage-simulator/original/offlinePreview.ts)。

## 本轮验证

- 走实际离线 HTTP 接口及浏览器演算配置入口，482 次普通、253 次紧急均完成场景条件和路线投影，无加载错误。「建制」在两种条件下均留下上述两条敌人定义缺失。
- 无界面 WebGL 回归覆盖六主题代表关卡、紧急作战、路障、分阶段播放和「失恒常量」的敌人与装置召唤。验证布局中缩放、播放区和进度在上，演算与显示设置在下，覆盖宽窄窗口。全量项为配置和资源核验，逐帧播放使用代表样本。
- 274 项前端回归、3 项播放与布局测试、3 项资源快照和路由测试通过。
