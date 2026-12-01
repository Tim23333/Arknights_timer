# Windows 安装向导 · Npcap 失败恢复验收

## 2026-11-29 实测

测试对象为 3.6.4 Windows x64 简体中文本机验证包，内置原厂 Npcap 1.87。使用当时工作树的 `desktop/packaging/windows.iss`，程序文件取自已验收的标准包。

| 核验项 | 记录 |
| --- | --- |
| 内置版安装包 SHA-256 | `7ce11993e6c95df754d913df8cf7a1c88fe48dd9ec2342953c4cb9e6b3b99658` |
| 标准包 SHA-256 | `fdf9e17024e82ee2586bf920fcd25ca495599eb2a93e242a07e66c4a040cf96a` |
| 包内 Npcap SHA-256 | `142c234f09a9618d7cdc2c37f607d6fc06615fad5581f728b60d4ad659f906bd`，原厂签名校验通过 |
| 安装文件 | 完整安装后，逐个比对标准包的 3493 个程序文件，哈希全部相同。新增文件为 `resources/dependencies/vendor-npcap.exe` |
| 主机环境 | Npcap 1.90 已安装。真实驱动首次安装、授权后重装及重启生效仍待在独立 Windows 环境验收 |

### 完整安装包

旧版复现了两条互相矛盾的提示。Npcap 返回可恢复错误时，Inno Setup 会在具体原因后追加通用退出提示。修复限定在本次 Npcap 准备阶段出错的页面，保留具体原因和错误码。

实测从已安装驱动的「重新安装 Npcap 网卡驱动」入口进入。签名通过后，测试进程独占打开本次向导解出的 `vendor-npcap.exe`，使真实安装辅助程序读取失败。首次安装尝试和返回重试各得到一次 `Npcap Install: 21`。两次页面均显示以下文字。

> Npcap 安装未完成（21）。
> 点“上一步”返回后可重试，也可取消勾选 Npcap 继续安装工具包。

第二次返回后，释放文件句柄并取消勾选。工具包显示「完成」，安装日志记录 `Installation process succeeded.`，安装目录存在 `resources/app.asar`。跳过后没有第三次调用驱动安装。本轮的 21 由受控文件占用触发，早前 UAC 返回 21 的底层原因仍未确定。

复测实际 EXE 时，给安装向导指定独立的 `/DIR` 和 `/LOG`，在无工具包安装登记的测试账户中操作。日志中 `Extracting temporary file:` 给出本次向导解出的驱动路径。在签名通过、点击「安装」之前，用另一个 PowerShell 窗口持有句柄，在验证两次失败后释放。

```powershell
$handle = [IO.File]::Open($extractedDriver, 'Open', 'Read', 'None')
# 保持窗口打开，在向导中完成两次尝试后执行下一行
$handle.Dispose()
```

### 可重复的成功与失败用例

仓库中的测试构建器读取当前安装脚本的整个 `[Code]` 段，在独立的简体中文 Inno 向导中运行。驱动辅助程序返回指定结果，安装内容为一个文本文件。每组用例单独启动一次向导，并检查完成页、安装文件和日志中的调用次数。以下七组均已通过。

| 场景 | 初始检测 | 首次安装返回 | 安装后检测 | 操作与结果 |
| --- | ---: | ---: | ---: | --- |
| 首次安装成功 | 10 | 0 | 0 | 勾选「安装」，复检通过，进入完成页 |
| 重装成功 | 0 | 0 | 0 | 勾选「重新安装」，复检通过，进入完成页 |
| 用户取消 | 10 | 1223 | 10 | 出现取消原因，返回取消勾选，完成安装 |
| 驱动失败后跳过 | 0 | 1603 | 0 | 显示 1603，返回取消勾选，完成安装，驱动只调用一次 |
| 驱动失败后重试 | 0 | 1603 | 0 | 返回保留勾选，再次安装返回 0，复检通过，完成安装，驱动共调用两次 |
| 返回成功但未检出驱动 | 10 | 0 | 10 | 提示尚未检测到 Npcap，返回跳过后完成安装 |
| 驱动要求重启 | 10 | 3010 | 0 | 工具包进入完成页。测试使用 `/NORESTART` |

在仓库根目录按下例重放“失败后重试”。另外六组替换表中的三个返回码即可。每次启动有独立的尝试计数，第二次安装调用返回 0。向导中的签名检查使用测试结果，真实文件签名由完整安装包和辅助程序测试单独核验。

```powershell
$qa = Join-Path $env:TEMP ('npcap-wizard-' + [guid]::NewGuid())
python desktop/test/build-npcap-wizard-fixture.py --iscc (Get-Command ISCC.exe).Source --output $qa
$env:NPCAP_QA_DETECT_BEFORE = '0'
$env:NPCAP_QA_FIRST_RESULT = '1603'
$env:NPCAP_QA_DETECT_AFTER = '0'
& "$qa/NpcapWizard-QA.exe" /NORESTART "/LOG=$qa/retry.log"
```

真实辅助程序的回归命令为 `node --test desktop/test/npcap-installer.cjs`。本轮用 `BREEZE_TEST_NPCAP_INSTALLER` 指向原厂文件，7 项均通过，覆盖本机检测、合法签名、被改动的原厂文件及错误签名方。后续排查可先核对安装包哈希，再对照 `Npcap Detect`、`Verify`、`Install` 和重试次数。

### 校验与复检的错误分类

2026-11-29 使用同一测试构建器，在隔离的 Windows 桌面操作向导并核对页面文案和安装结果。`NPCAP_QA_VERIFY_RESULT` 控制包内文件校验，默认返回 0。以下用例均进入完成页并写出测试文件。

| 辅助程序返回 | 向导显示 | 完成路径 |
| --- | --- | --- |
| Verify 20 | 包内文件未通过 Npcap 原厂签名校验 | 关闭提示，取消勾选，继续安装 |
| Verify 21 | 无法校验包内 Npcap 安装文件（21） | 关闭提示，取消勾选，继续安装 |
| Install 0，Detect 11 | Npcap 驱动服务已禁用 | 返回并取消勾选，继续安装 |
| Install 0，Detect 21 | 无法确认 Npcap 安装状态（21） | 返回并取消勾选，继续安装 |
| Install 1603 | Npcap 安装未完成（1603） | 返回保留勾选，重试并通过复检 |
| Install 0，Detect 0 | 成功 | 直接完成 |

首次打开可选组件页时，另用独立向导验证了两种初始检测结果。将 `NPCAP_QA_DETECT_BEFORE` 分别设为 11 和 21，首次安装返回和安装后检测均设为 0。

| 初始检测 | 选项与提示 | 完成路径 |
| --- | --- | --- |
| Detect 11 | 显示「重新安装 Npcap 网卡驱动」，提示服务已禁用 | 勾选后调用一次安装，复检成功，进入完成页 |
| Detect 21 | 显示「安装或重新安装 Npcap 网卡驱动」，提示无法检测并显示 21 | 勾选后调用一次安装，复检成功，进入完成页 |
