# 无界面后台与 Electron 发行包

正式入口、目录和资源归属见 [Electron 统一前端](../docs/architecture/ELECTRON_FRONTEND.md)。Python 后台只运行 QtCore 事件循环及采集服务；用户界面、寻址向导、日志和迷你窗口由 Electron 提供。

在仓库根目录执行：

```powershell
python -m pip install -r backend/requirements.txt
npm ci
npm run build
npm start
```

可通过 `BREEZE_PYTHON` 指定 Python 解释器。独立后台开发使用 `python backend/run.py --webui --webui-port 8774`；`--desktop-host` 和 ready-file/父进程管道由 Electron 内部配置，手工启动不使用这个参数。

Windows 源码启动时，Electron 会核对它启动的进程 PID 和后台就绪文件中的 PID。如果使用虚拟环境后提示“后端启动标识与本窗口不匹配”，请检查该环境的 Python 启动器是否又创建了一个进程。可在已激活虚拟环境的 PowerShell 中直接指定基础解释器，并保留当前环境的依赖目录。以下设置只影响当前终端及其子进程。

```powershell
$env:BREEZE_PYTHON = python -c "import sys; print(sys._base_executable)"
$packages = python -c "import sysconfig; print(sysconfig.get_path('purelib'))"
$env:PYTHONPATH = (@($packages, $env:PYTHONPATH) | Where-Object { $_ }) -join ';'
npm start
```

Windows x64 单文件免安装版：

```powershell
npm run make:exe
```

分发 `desktop/out/make/exe/win32/x64/` 下对应版本的 EXE。将 EXE 放在可写目录，双击即可启动。首次运行会创建 EXE 同目录的 `data`，并将程序文件展开到 `data/runtime`。用户配置和日志也默认保存在 `data` 下。构建使用 Windows 自带的 .NET Framework 4.x 编译器。下面的正式 ZIP 是此流程的构建输入，也可在需要手动解压时单独分发。

Windows x64 ZIP：

```powershell
npm run make
```

构建机器需要 Rust/cargo、MSVC、Python/PyInstaller，以及 memsrv 构建工具。工具链通过本机 PATH 或显式环境配置，不把开发机工具路径写入发行程序。默认发行流程会构建后台、卫戍 Rust 引擎和 memsrv，并生成一个正式 ZIP。已有经过核验的正式后台包可用 `BREEZE_BACKEND_BUNDLE` 指定，发行校验会拒绝包含 `TEST_BUILD` 标记的后台包。版本以 `backend/app/version.py` 为准。

仅构建后台用于诊断：

```powershell
python backend/build_exe.py --onedir --console --name breeze-backend
```

正常输出为 `backend/dist/breeze-backend/`。其中 `breeze-backend.exe` 同时承担后台和按需权限助手职责；不再内嵌或提取第二个寻址 UI。独立后台包需要 Electron 发行流程提供编译 UI、核心资源与插件资源。不要把 sidecar exe 当作完整桌面发行包。

Windows 桌面发行包只包含 Electron 和 Qt 的简体中文翻译。运行 `npm run make:installer` 时会复核 ZIP 的语言文件。安装器采用 LZMA2 压缩，并在支持 NTFS 压缩的卷上对只读游戏数据启用透明压缩。游戏表的路径、文件内容和清单哈希保持一致。

调整 Windows 安装流程后，可按 [Npcap 安装向导验收记录](../docs/NPCAP_INSTALLER_ACCEPTANCE.md) 复测驱动成功后的续装、失败重试与跳过。记录附有完整安装包的故障复现步骤和独立测试向导的构建命令。

### Windows 安装版的更新与数据归属

运行 `npm run make` 后，将 `BREEZE_NPCAP_REDIST_INSTALLER` 指向获准分发的 Npcap 安装文件，执行 `npm run make:installer`。正式安装包位于
`desktop/out/make/setup/win32/x64/bundled/`，对应的 `.release.json` 记录安装包、输入 ZIP 和内置 Npcap 安装程序的 SHA-256。
安装版由当前 Windows 用户安装，默认位置为 `%LOCALAPPDATA%\Programs\BreezeToolkit`。

```text
微风的工具包.exe      桌面启动器，开始菜单指向这里
app/                 Electron、Python 后台、随包资源、版本标识和程序文件清单
data/                默认数据目录，以及 Electron 的 desktop-profile
uninstall/           首次安装的卸载程序与日志
```

旧版平铺安装原地升级后，卸载文件继续位于原来的目录。每次安装以当前版本的文件记录替换旧卸载记录，已退役的程序路径可以重新用于存放个人文件。

普通卸载会核验当前用户的安装登记、程序目录标识和两份文件清单。归属无法确认时会停止，清单损坏可用同版安装包修复。程序文件通过同一个 Windows 句柄核对安装时的文件标识、SHA-256 并删除。修改过的文件、同名替换项、被占用的文件和指向外部的子目录会保留，界面列出路径和原因，静默卸载可通过 `/LOG` 查看。系统只移除仍为空的原程序目录，用户数据和导出文件保留。
安装版通过 `%LOCALAPPDATA%\BreezeToolkit\bootstrap\data-location.json` 找到当前数据目录。
迁移过数据的用户继续使用已经选定的目录。便携 ZIP 和单文件 EXE 在程序旁的
`bootstrap/` 保存位置指针。指针描述数据位置，用户设置位于实际数据目录的 `config/`。

| 操作 | 设置、卫戍战报、草稿、自定义素材、受管导出 | 手动另存到桌面等外部目录的文件 | 已安装资源版本与激活选择 |
|---|---|---|---|
| 更新覆盖（默认） | 保留，旧版设置按需迁入 | 保留 | 保留 |
| 完全覆盖 | 清除，下一次打开时使用默认设置 | 保留 | 保留 |

“受管导出”指工具包数据目录下的 `exports/`。完全覆盖还会清理受管缓存、日志和浏览器状态。
遇到占用、无法核对的外置数据目录或尚未完成的数据迁移，先关闭工具包或完成迁移，再重试。
首次安装可以选择存放安装包和普通文件的目录。若启动器、程序目录、卸载目录或数据目录等与现有内容冲突，向导会指出具体名称。已有安装仍按安装登记和数据归属记录处理。

正式发布输出在 `desktop/out/make/zip/win32/x64/`，包含完整桌面 ZIP 和 `.release.json` 字节数/SHA256 清单。用户解压整个 ZIP，打开「微风的工具包.exe」，无需系统 Python 或 Rust。用户数据在可写程序目录旁的 data，应用资源在 resources 中只读提供。

发布校验覆盖资源原始哈希、所有 HTML/宿主入口、源码与构建产物一致性、游戏数据清单、目标目录残留及开发机 ADB 配置排除。移动整个工具包目录后，资源库迁移不会因绝对路径变化重复执行。日志沿用按时间清理和 300MB FIFO 配额。

离线窗口验收不触发真实 UAC 或游戏读取。发布前仍需按实际目标环境确认管理员授权、模拟器及联机采集链路。
