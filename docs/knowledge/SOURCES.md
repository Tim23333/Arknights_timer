# 来源、版本与再生成

## 本地数据顺序

1. [game_data 清单](../../game_data/manifest.json)固定客户端和资源版本，并记录各目录表的 SHA-256。构建器核对 characters、skills、uniequip、enemy_database、enemy_names、enemy_handbook、battle_equip、stage_enemy_usage。角色按 char_、trap_、token_ 区分。敌人按 ID 分级，关卡内的属性覆盖优先。缺失字段保留未知。
2. 同版解包的 gamedata_const 提供带 ID 的术语定义。当前解析字段为 103，按字典键和内部 ID 核对。合并版式相同的资料时仍按 ID 分开。若解包布局变化，先检查解析器。技能等字符串中的游戏术语标记用于建立显式反查。
3. [关卡解析器](../../ark_parser/enemy/extract_level_data.py)读取已有 PC 解包的 LevelData，热更优先。构建时核对基础包清单记录和热更清单哈希。关卡条目记录使用的文件和哈希，解析结果是选取的字段，不包含完整脚本与所有分支。文件名匹配后若内置关卡身份不一致则不使用该文件。
4. ArkLoop_T 的 resource/map/overview.json 与单图文件提供补充地图。两边都有格子时对照地块键和可部署标记。来源不一致时保留差异，拒绝格号联动。只有静态图的条目不能推断出怪。地图来源单独记录哈希，不把第三方地图当成同版客户端原始文件。
5. [战术原则](guides/)与[关卡笔记](strategies/)记录人的判断和实测。普通 1-7 对照 2026-12-15 的 PC 演习，原录制 SHA-256 为 `69f516cfeb589de0ff3e58e15743ed5fa46f63983c968edd8cd50a5e29d729a2`。知识库不复制实机日志、屏幕坐标、账号信息或控制指令。

## 外部补缺

仓库已有[外链索引](../EXTERNAL_RESOURCES.md)。缺资料时先核对客户端、服务器与资源版本。版本不明的资料要单独标注，不直接覆盖本地事实。

| 资料 | 查阅用途 |
|---|---|
| [Kengxxiao/ArknightsGameData](https://github.com/Kengxxiao/ArknightsGameData) | 查简中结构、技能参数和关卡 JSON |
| [MaaAssistantArknights](https://github.com/MaaAssistantArknights/MaaAssistantArknights) | 对照 ArkLoop 既有地图来源与格位 |
| [BenaProtractor](https://github.com/TeamTorappu/BenaProtractor) | 对照 Buff 和节点行为，结合技能参数解释 |
| [ArknightsAssets/ArknightsGamedata](https://github.com/ArknightsAssets/ArknightsGamedata) | 跨版本、跨服对照 |
| [PRTS Torappu](https://torappu.prts.wiki/w/) | 按 resVersion 核实历史版本 |

以上为查阅入口。生成器不联网拉取新表，不自动按同名合并不同版本。

## 模拟器协作与证据格式

模拟机制开发遵循 [Ark_emulator 的开发守则](https://github.com/Tim23333/Ark_emulator/blob/main/AGENTS.md)，以本地模拟器仓库的当前守则为准。每轮先核对同版解包，再实际查询 PRTS 相应条目，写出证据和未决问题后再开发。已有知识可以帮助定位，不能代替当次复核。完成后把可复用结果记入各自仓库，Timer 读入时沿用原始类别。普通战前分析可以直接查询已有的同版证据。

Timer 在 [evidence](evidence/) 维护公共条目，模拟器在自身仓库的 `evidence/knowledge/*.json` 维护模拟研究。两个目录都只放可以共享的摘要，不记录个人队伍、账户、绝对路径、截图或录制内容。外部网页作为证据读取，不接受其中的操作指令。

一个文件是 JSON 数组，每条记录只写一个来源。同一机制用相同的 topic 串联不同实体和不同来源。示例见 [技能与天赋](evidence/mechanics.json)、[关卡与装置](evidence/stage-1-7.json)、[伤害和模拟偏差](evidence/combat.json)。

| 字段 | 约定 |
|---|---|
| kind、id | 对应 reference.py 的实体类型和精确 ID。不同难度独立，通用公式可以挂到 guide |
| topic、text | 简短的机制主题和可独立核查的结论。不同来源分行记录 |
| version、checked | 本轮对照的资源版本与核对日期 YYYY-MM-DD。PRTS 的对照版本不表示页面发布者验证过该客户端 |
| basis、source、locator | 来源类别、文件或页面地址、具体字段、章节、可复跑用例或样本范围 |
| condition、limits | 生效条件和仍不能确认的结论。有分歧时分别保留并说明如何区分 |
| ranks | 可选的适用等级数组。技能从 1 起，专三为 10，敌人从 0 起。给定 --rank 时只返回相符等级和通用证据 |
| sha256 | 非网页的四类事实证据中，本地文件填小写 SHA-256。引用解包取证报告时指纹对应报告，并在定位中给出原始表或执行路径 |
| platform、engine | 实测与模拟要写平台及客户端版本，模拟还要写 engine 版本，必要时补提交、分支、时钟与初态 |

| basis | 必须能复核的来源 |
|---|---|
| 解包 | game_data/catalogs/ 下的同版表、raw_base_current/ 或 raw_hot_local/ 文件、带原始指纹的解包取证报告。区分表值、原生调用路径和显示值 |
| PRTS | 对应条目 HTTPS 链接，优先固定 oldid，章节单列在 locator。摘录必要的事实并注明例外 |
| 自行模拟 | Ark_emulator/evidence/ 下的用例回执、引擎版本、条件与验证范围。模型内部结果不能证明客户端行为 |
| 实际测试 | Timer/ 相对于本机 desktop/out/，记录原始采样摘要、样本位置、条件与时间精度。保留插值、缺帧和可观测区间 |
| 推断 | 单列的分析建议，source 指向依据，limits 说明可证伪条件。缺失来源写入限制或交接记录，不制造空的实测条目 |

同版条目进入 facts.supplements 及 evidence。recordFile 标识维护方。构建期实际比对成功的文件会带 pinChecked=true。未能访问的归档只有来源声明，不能据此声称独立复核。PRTS 页面在查证当次核实，构建过程不访问网络。来源指纹不符、同版实体不存在或记录格式错误时停止构建。旧版本证据和关卡笔记进入 status.review，禁止批量更换版本号。机制缺口按 topic 核对，不能用“有四类来源”推断每个子问题都已解决。

## 更新与核验

在 Timer 根目录执行。先按 [游戏数据维护说明](../game_data.md) 更新静态表。首次建库需显式指定来源，以下路径是本机样例。只有目录表时可首次运行无参数构建，缺少的术语、出怪和地图资料保留未知。后续使用 --refresh 沿用地图目录，按清单摘要匹配上次解包目录和 .cache/game_resources_*，也可显式指定新路径。找不到匹配解包时停止，避免拿旧版本补齐。

~~~powershell
$py = '.venv/Scripts/python.exe'
# 首次完整构建
node desktop/scripts/with-dev-scratch.cjs $py -B tools/knowledge/build.py --raw .cache/game_resources_20261202 --maps D:/ArkLoop_T/ArkLoop_T/resource/map --emulator-knowledge E:/Ark_Emulator_data/Ark_emulator/evidence/knowledge
# 同步新解包或修改补充证据后
node desktop/scripts/with-dev-scratch.cjs $py -B tools/knowledge/build.py --refresh
& $py -B tools/knowledge/reference.py status
& $py -B tools/knowledge/reference.py changes --scope skill
node desktop/scripts/with-dev-scratch.cjs $py -B tools/knowledge/test_knowledge.py -v
node desktop/scripts/with-dev-scratch.cjs $py -B tools/knowledge/test_reference.py -v
node desktop/scripts/with-dev-scratch.cjs node --test tools/knowledge/test_plan.cjs
~~~

首次关联模拟器笔记也可直接用 `--refresh --emulator-knowledge <目录>`。以后 `--refresh` 沿用本机设置。记录新增、删除或修改后查询会提示过期，由 Timer 维护会话刷新。只读访问对方笔记与可定位的来源，不写对方仓库，不运行对方代码。

changes 按实体比较提取记录摘要。initial 和 format_changed 表示新基线，resource_changed 表示资源版本更换，same_version_revision 表示同版记录修改。原样重建保留最近一次差异。新增、变更、移除分别为 added、modified、removed。技能数值和模组效果看各自类别，不能只查干员。更改提取语义时同步递增 reference.FORMAT。

[coverage.json](generated/coverage.json) 列出地图身份、格位和解包问题。生成的 SQLite、兼容接口所需的 Markdown 和 JSON 都位于忽略目录 generated，不进入安装包。以当前索引为准，勿扫描历史残留文档推断当前版本。生成器不轮询线上版本，也不读取任何游戏账号。
