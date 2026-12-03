# Ark_data 标准更新流程

- `dump.cs` 和 `stringliteral.json` 保存类、字段、方法签名和字符串。`Il2CppDumper_current/` 保持这两份文件与根目录一致。
- `il2cpp.h`、`script.json` 和 `DummyDll/` 供本地静态分析，由 Il2CppDumper 一起生成。
- `manifest.json` 记录客户端版本、输入指纹、导出数量和各文件的 SHA-256。

## 1. 确认本次输入

在鹰角启动器完成 PC 客户端和游戏内资源更新。在指定的本机 MuMu 启动同版本游戏，启用 Root。以 [官方 Windows 版本接口](https://ak-conf.hypergryph.com/config/prod/official/Windows/version) 返回的 `clientVersion` 和 `resVersion` 为准。核对本机 `PersistentData/Bundles/hot_update_list.json` 与官方清单字节一致，并记录基础包和热更包的版本及 SHA-256。客户端版本同号时，仍要独立核对资源版本。

PC 的 `GameAssembly.dll`、`Arknights_Data/il2cpp_data/Metadata/global-metadata.dat` 和 `Arknights_Data/globalgamemanagers` 必须来自同一个已更新安装。记录三个输入文件的 SHA-256，并从 `globalgamemanagers` 的 `PlayerSettings` 确认客户端版本。Android 从指定 MuMu 取 APK，核对运行进程实际使用的 APK 指纹，独立提取 ARM64 字段表。

## 2. 全量重建并覆盖 Ark_data

每次在一个空的缓存工作目录中执行完整 Il2CppDumper 导出。仓库根目录可调用现有提取函数，路径按本机安装填写。

```powershell
.venv\Scripts\python.exe -c "from pathlib import Path; from tempfile import mkdtemp; from tools.game_update.update import dump_pc; cache = Path('.cache').resolve(); cache.mkdir(exist_ok=True); dump, metadata = dump_pc(Path(r'E:\Hypergryph Launcher\games\Arknights'), Path(mkdtemp(prefix='ark-data-', dir=cache)), full=True); print(dump, metadata)"
```

命令会打印本次新建的 `pc_dump` 路径。`dump_pc` 会复制工具和配置，用现有脚本转换元数据副本，再启用结构、字符串和桩程序集的完整导出。核对 Dumper 日志、`dump.cs` 类型定义数、`script.json`、`il2cpp.h`、字符串表和 `DummyDll`。将 `stringliteral.json` 统一成 LF。

校验通过后，用该批产物覆盖主目录的 `dump.cs`、`stringliteral.json`、`il2cpp.h`、`script.json`，整目录替换 `DummyDll/`，并同步覆盖 `Il2CppDumper_current/` 的两份文件。重新生成 `manifest.json`，登记输入和产物的 SHA-256、大小和数量。两份 dump 和两份字符串表的哈希分别必须相同。成功后只有这一份当前数据布局，不保留上一次导出、旧桩程序集或持续回退目录。

## 3. 全量重建工具包运行数据

运行 [游戏数据更新入口](../docs/game_data.md#更新)。在新工作目录中按当前 Windows 资源清单选取有效基础包和热更包，只使用该版列出的资源。本机缺少的按需包从同一资源版本的官方 CDN 补齐。用本次 PC dump 生成资源 schema，重新提取全部资源表及衍生目录，同时写入独立的 PC x64 和 Android ARM64 偏移。

候选应通过来源、字段、表覆盖和 SHA-256 校验，再整目录发布 `game_data/`。切换失败时恢复当前可用目录，成功后清除临时回退目录和提取缓存。四份卫戍 JSON 在同一步从本次资源重建，赛季生效区间、输入和输出哈希统一登记到 `game_data/manifest.json`，具体要求见游戏数据说明。

发布前记录客户端和资源版本、偏移和 schema 依据、回归结果及实战验收范围。静态提取和 Android 活进程字段表校验分别登记，关卡采集结果须另行验证。
