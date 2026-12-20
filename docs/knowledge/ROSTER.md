# 按本次用户的练度分析

仅针对本次请求显式传入的名单运行。默认查询不加载练度。规则只做初筛，需结合 [结构化事实](README.md) 复核技能、天赋、模组和交互。公共库不保存个人信息。测试使用[虚构练度](examples/starter.txt)。

## 名单格式

纯文本使用 UTF-8，每行一人，用空格、逗号或中文逗号分隔。

| 顺序 | 信息 | 约定 |
|---|---|---|
| 1 | 名称或 charId | 同名时填写 ID |
| 2 | 精英阶段 | 0、1、2 |
| 3 | 等级 | 在该精英阶段上限内 |
| 4 | 潜能 | 1 到 6，可从此列开始省略 |
| 5、6 | 当前技能序号与等级 | 序号从 1 起。专一、专二、专三分别填 8、9、10。两列同时提供或同时省略 |
| 7 | 本关首次部署费用 | 可选，优先于表估。不要把其他关卡的临时折扣当作通用费用 |

~~~text
芬 0 40 6 1 4
克洛丝 1 55 6 1 7
芙蓉 1 55
~~~

JSON 支持干员数组、包含 operators 或 squad 的对象，以及 Timer 的单条 stage.updated 消息。只使用提供的名单，不会推断账号中还有哪些人。编队快照仅代表该次出战，不能替代全账号练度表。

~~~json
{
  "operators": [
    {"charId":"char_123_fang","phase":0,"level":40,"potentialRank":5,"skillIndex":0,"skillLvl":4},
    {"charName":"克洛丝","phase":1,"level":55,"potentialRank":5,"skillIndex":0,"skillLvl":7,"cost":9},
    {"charName":"芙蓉","phase":1,"level":55},
    {"charName":"能天使","phase":2,"level":90,"skillIndex":2,"skillLvl":10,"isAssistChar":true}
  ]
}
~~~

JSON 与 Timer 保持一致，potentialRank 和 skillIndex 从 0 起。skillId 能唯一确定技能时可以代替 skillIndex。可提供 uniequipId 与 uniequipLevel 标注装备。未提供的技能不会自动补成专三。每人按本次选定的一个技能分析，换技能后重新分析。

- available 为 false 时排除。owned 为 false 时仅允许显式标为助战且本次放行的条目。
- isAssistChar 为 true 时默认排除。允许助战时最多加入一名。上游缺少助战标记时，请先向当前用户核实。
- 实际卡费未知时按精英阶段与已知潜能中的费用降低条目估算。未知潜能使用基础费用并明确标记。信赖、模组效果、天赋、特殊模式费用与局内加成均未自动计算。

## 分析与复盘

1. 先确认准确 stageId 与难度。查看关卡基础费用、地面路线、飞行引用、出怪分组、目标数量与机制说明。只有地图双源一致才给出共同检查点。缺少关卡结构、敌人或初始费时只保留练度核对。
2. 按实际精英阶段、等级、潜能和技能解锁条件筛选。只从本次可用名单中寻找首挡、清群、对空、回费、治疗与火力候选。岗位可以兼任，替补需在换人前复核，不能将同一人同时放在两路。
3. 规则优先考虑开局是否能付费、基础阻挡与练度。防御最高的已知敌人达到首选远程基础攻击估值的六成时提示检查法术输出。该比例是提醒阈值。主波次单个出怪动作声明至少 3 个目标时会提示清群，实际密度要复核出场间隔。速射手用于保守筛选对空候选，缺少速射手不意味着必然无法对空。
4. 再由 AI 结合用户要求、现有技能效果、实际地图、敌人路线和特殊规则，给出部署位置与方向、条件顺序、替换方案及观察点。遇到关键缺口，先指出缺少的能力或信息。规则结果不证明伤害、技能精确时点或通关。
5. 公共笔记只记录可复用的条件与经验。个人名单、具体练度、账户标识和本次策略不写进公共层。下一次分析必须重新指定名单，不能默认沿用上局的队伍。

## 命令行与 AI

从 Timer 仓库根目录运行。基础检索使用 Python，带名单分析时需要本机 Node.js。规则实现位于 tools/knowledge/evaluate.cjs。

~~~powershell
python -B tools/knowledge/cli.py stage 1-7 --roster docs/knowledge/examples/starter.txt
python -B tools/knowledge/cli.py stage 2-8 --roster docs/knowledge/examples/starter.txt --json
~~~

使用 --roster - 从标准输入读取。助战由 --allow-support 显式启用。JSON 的 markdown 字段始终为公共文档，单次结果单独放入 analysis，其 schema 为 ark-plan/v1。没有 --roster 时不携带个人结果。调用方应按本次用户、关卡和名单隔离结果，不能只按关卡缓存个性化输出。

ArkLoop 原有的只读战前查询继续只取公共条目和地图。需要个性化结论时，用同一关卡 ID 调用上述入口，复核地图和条件后再做决策。此功能不会创建队列或发送游戏指令。
