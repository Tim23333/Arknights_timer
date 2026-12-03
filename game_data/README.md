# 游戏版本数据

`game_data/` 是桌面端和内存工具当前使用的数据目录。替换它并重启程序即可
加载新数据；读取算法或协议发生变化时仍需要更新代码。

## 当前目录

- `manifest.json`：数据版本、PC 和 Android 客户端版本、官方资源清单与文件 SHA-256。
- `tables/`：基础包与热更按逻辑表名合并后的二进制表，文件名不含版本哈希。
- `catalogs/`：干员、技能、装备、敌人、关卡元数据、名称和动作生效帧 JSON。
- `offsets/android_arm64.json`：ADB 读取器使用的结构、枚举及部署/RNG 布局。
- `offsets/pc_x64.json`：PC 客户端的结构对照资料，Android 读取器拒绝加载它。
- `schemas/table_fields.json`：用当前 PC 结构源生成的关卡、干员和敌人属性字段序号。
- `overrides/`：手工修正。完整更新仅重新写入与本次 Android 二进制及元数据指纹一致的关卡计数绑定。
- `reference/<平台>/dump.cs`：偏移生成来源。Android 文件只包含本工具依赖的
  字段/枚举，由模拟器运行中的 IL2CPP 字段偏移表提取，不推断受保护的方法表。

源码运行时默认读取仓库的 `game_data/`。打包后优先读取 EXE 旁的同名目录，
没有外置目录时读取内嵌数据。可用 `ARKNIGHTS_GAME_DATA_DIR` 指定其他完整目录。
标准发布选用带完整清单的当前版本 `game_data/`，更新后以诊断信息中的版本为准。

## 更新

1. 按 [Ark_data 标准更新流程](../Ark_data/README.md) 核对并覆盖 PC 静态产物，完成 PC 客户端及资源更新。
2. 启动本机 MuMu 的同版本游戏，保持进程运行，开启模拟器 Root。
3. 先构建候选并校验。默认 PC 路径是
   `E:\Hypergryph Launcher\games\Arknights`，默认模拟器地址是
   `127.0.0.1:16384`。
4. 回归通过后，用同样的输入更新正式目录。双击项目根目录的 `更新游戏数据.bat` 可更新默认正式目录。重启桌面工具，检查诊断信息中的数据版本。

构建隔离候选的例子：

```powershell
.venv\Scripts\python.exe -m tools.game_update.update `
  --game "E:\Hypergryph Launcher\games\Arknights" `
  --android-serial 127.0.0.1:16384 `
  --output .cache/game_data_candidate
```

每次在 `.cache/game_update/` 下创建独立临时目录。程序核对官方 Windows 版本和本机热更清单，按该版本选择基础包和热更包，重新提取全部表、目录和偏移。官方清单内本机缺少的按需包直接从该资源版本下载。解包工具只在缓存副本旁写入 CAB。

校验通过后整目录替换目标。失败恢复切换前的目录，成功清除临时回退目录及提取缓存。旧资源表、旧输出中的额外文件和旧提取缓存不参与新包生成。

卫戍的基础数据、敌人战力、操作和商店图片映射随本次活动表、敌人数据库及角色表全量重建。用本次 PC dump 确定字段序号，按官方活动表中的生效区间选取赛季配置，分别提取赛季和教学模式的数据。`manifest.json` 记录所选赛季、生效区间、输入和四份输出的 SHA-256。赛季无法唯一识别、必需数据缺失或发布前赛季已切换时，停止替换正式目录。

ADB 始终明确指定本地模拟器地址，拒绝手机序列号，不使用默认连接设备。
更新过程中会读取 MuMu 的安装包和运行中进程的结构表，不修改游戏内存。

Android profile 同时记录经字段布局校验的 Scheduler 波次协程类型名。
编译器生成的数字后缀变化不会继续使用旧类名；字段布局或身份不符仍拒绝读取。
涉及读取逻辑的适配需要使用更新后的源码或重新打包的程序，单独替换数据目录
不能给旧 EXE 增加新的读取逻辑。
新增的常规关卡计数在定位时核对运行进程映射的 APK 指纹。无法确认来源或读取连接
已更换时，这些字段显示为来源未验证，重新定位后可重新确认。

## 手工修正

例如调整一个名称，创建 `overrides/char_names.json`：

```json
{
  "char_002_amiya": "阿米娅"
}
```

名称、敌人数据库和生效帧分别使用 `char_names.json`、`enemy_names.json`、
`effect_frames.json`。结构修正使用 `overrides/android_arm64.json`，按原文件
的 `classes` / `runtime` 层级填写；只能修正 Android 数据，不能改变 `platform`。
字典递归合并，列表和标量整体替换。重启程序后加载结构修正。

生成文件的完整性校验用于检查提取结果。手工修正放在 overrides 中，避免
直接改动生成文件后无法判断它是否完整。新增 JSON 字段需符合对应加载器的格式。

## 校验

```powershell
.venv\Scripts\python.exe -c "from pathlib import Path; from tools.game_data import validate_bundle; print(validate_bundle(Path('game_data')))"
```

输出 `[]` 表示 manifest 中列出的生成文件哈希全部匹配。结构提取校验、离线
测试和真实关卡监控是不同的验证结果；完成源数据提取并不代表所有关卡已验收。

metadata 布局参考：
[Il2CppDumper v6.7.46](https://github.com/Perfare/Il2CppDumper/tree/8a521b9c180cf13499253f0818cbc729dca767cb)。
