# 战斗采集

在项目根目录开发两端采集，统一执行 Python 模块和测试。两端共用工作台，具体连接、只读授权和采集生命周期由 backend/app/runtime 管理。

| 目录 | 入口和职责 |
|---|---|
| [emulator](emulator/) | 模拟器采集，详见下表 |
| [pc](pc/) | Windows 客户端采集，入口为 pc_battle.py，原生批量读取库位于 pc_native_batch/ |
| [../tools](../tools/) | 共享游戏数据、定位缓存、卫戍引擎、资源构建和维护工具 |

部分 PC 字段解析复用模拟器侧的数据模型。维护时保留两端的字段状态、来源帧、会话身份和采集策略。

## 模拟器

| 子目录 | 功能 |
|---|---|
| `timer/` | 游戏时间（float）与逻辑帧数（uint32）内存寻址 |
| `speed_scanner/` | 倍速等级 / 暂停状态寻址 |
| `enemy_health/` | 敌方实时监控（adb + 设备侧 memsrv，60Hz 快照） |
| `ak_live_rng/` | 战斗/表现双随机数引擎实时追踪与预测 |
| `deploy_tracker/` | 部署/技能/撤退操作记录（BattleLogger），支持导出 JSON |
| `character_status/` | 干员实时状态读取 |
| `stage_global_state/` | 关卡全局状态、波次、计数器 |

## 验证

从仓库根目录执行以下命令。Windows 原生库的输出位置与后端开发模式一致。

```sh
python -m pytest backend tools core
cargo build --release --locked --manifest-path core/pc/pc_native_batch/Cargo.toml --target-dir backend/build/pc_native_batch
```
