# 明日方舟外链资源

这里集中记录资源包查看工具、静态数据仓库和历史资源站点。按需下载的资料放在 `external_sources/references/`，该目录已由 `.gitignore` 排除。正式 `game_data/` 的生成与校验流程见 [游戏数据维护说明](game_data.md)。

| 截图编号 | 资源 | 内容与用途 | 入口 |
| --- | --- | --- | --- |
| 1 | AssetStudio Web | 在浏览器里解析 Unity AssetBundle，可查看或导出图片、文本、Spine、音频等。按项目说明，本地文件在浏览器内处理。联网浏览明日方舟资源使用其 Repository 功能，设置方式见项目 Wiki。 | [网页](https://as.arkntools.app/) · [源码](https://github.com/arkntools/asset-studio-web) · [Repository 说明](https://github.com/arkntools/asset-studio-web/wiki/Repository) |
| 2 | 美术资源解包路径 | 截图标注为部分美术资源的包内路径索引。2026-11-09 访问只取得腾讯文档通用页面，具体路径有待核实。 | [腾讯文档](https://docs.qq.com/doc/DYUhjZGveWtpcXhT) |
| 3 | BenaProtractor（贝娜的量角器） | 面向机制阅读，解析和翻译 Buff、GlobalBuff 和节点行为。工具可从 Kengxxiao 或 PRTS Torappu 取简中数据，具体机制数值还要结合黑板参数。 | [源码](https://github.com/TeamTorappu/BenaProtractor) · [发布页](https://github.com/TeamTorappu/BenaProtractor/releases) · [数据源](https://github.com/TeamTorappu/BenaProtractor/blob/main/data_sources.py) |
| 4 | Kengxxiao/ArknightsGameData | 简中静态数据。`zh_CN/gamedata/` 下有 `excel/`、`levels/`、`story/`、`buff_table.json` 等，适合查表和核对字段。部分数据基于 OpenArknightsFBS 解析。 | [仓库](https://github.com/Kengxxiao/ArknightsGameData) · [数据目录](https://github.com/Kengxxiao/ArknightsGameData/tree/master/zh_CN/gamedata) |
| 5 | yuanyan3060/ArknightsGameResource | 兼有客户端素材与静态游戏数据。可找头像、半身像、敌人图、地图、技能和物品图标。根目录 `version` 可用于核对资源版本。 | [仓库](https://github.com/yuanyan3060/ArknightsGameResource) · [资源版本](https://github.com/yuanyan3060/ArknightsGameResource/blob/main/version) |
| 6 | ArknightsAssets/ArknightsGamedata | 通过 GitHub Actions 和 `arkprts` 获取游戏数据。仓库按 `cn`、`bili`、`en`、`jp`、`kr`、`tw` 分目录，适合查阅和对照不同服的数据。 | [仓库](https://github.com/ArknightsAssets/ArknightsGamedata) · [更新流程](https://github.com/ArknightsAssets/ArknightsGamedata/blob/master/.github/workflows/update.yml) |
| 7 | PRTS Torappu | 按客户端及资源版本查询清单、资源和已解析游戏表，可用于历史版本对照。站点由 `ak-asset-storage` 提供存储和查询，`torappu` 仓库提供独立的解包 CLI。 | [站点](https://torappu.prts.wiki/w/) · [存储服务](https://github.com/MooncellWiki/ak-asset-storage) · [解包工具](https://github.com/MooncellWiki/torappu) |
| 8 | Weedy | PRTS 的部分游戏内接口数据目录。可查公开的寻访、商店和危机合约信息 JSON。 | [文件目录](https://weedy.prts.wiki/) |

## 查询或下载 GitHub 仓库

在项目根目录打开 PowerShell，将 `$resourceRepo` 换成上表仓库链接中的 `所有者/仓库名`。第一条 Git 命令只查默认分支的提交，第二条按需下载该分支的当前快照。

```powershell
$resourceRepo = 'Kengxxiao/ArknightsGameData'
$resourceUrl = "https://github.com/${resourceRepo}.git"
$resourceRoot = 'external_sources/references'
$resourceTarget = Join-Path $resourceRoot ($resourceRepo -replace '/', '--')

git ls-remote $resourceUrl HEAD
New-Item -ItemType Directory -Path $resourceRoot -Force | Out-Null
git clone --depth 1 $resourceUrl $resourceTarget
```

已有本地副本时，可运行 `git -C $resourceTarget pull --ff-only` 更新，用 `git -C $resourceTarget rev-parse HEAD` 记录本次使用的提交。

## 查询 Torappu 版本与下载数据表

客户端版本号可对应多次热更。比如 `2.7.91` 在查验时有 2026-10-29 和 2026-11-06 两条资源记录。历史查询按 `resVersion` 选取，文件目录查询可以确认该版已解析出的表。版本清单最早可见 2020 年的记录，各版本提供的文件以实际目录为准。[版本清单 API](https://torappu.prts.wiki/api/v1/version)

```powershell
$torappu = 'https://torappu.prts.wiki'
(Invoke-RestMethod "$torappu/api/v1/version") |
    Where-Object clientVersion -eq '2.7.91' |
    Select-Object clientVersion, resVersion, isReady

$resourceVersion = '26-11-06-12-56-09-07186384'
$tableDir = [uri]::EscapeDataString("gamedata/$resourceVersion/excel/")
(Invoke-RestMethod "$torappu/api/v1/files?path=$tableDir&limit=20").results |
    Select-Object name, path, size
```

只需要单个表时，可直接下载对应文件。这里将 Torappu 的示例固定到具体资源版本，方便复查。

```powershell
$resourceRoot = 'external_sources/references'
New-Item -ItemType Directory -Path $resourceRoot -Force | Out-Null

Invoke-WebRequest 'https://raw.githubusercontent.com/Kengxxiao/ArknightsGameData/master/zh_CN/gamedata/excel/range_table.json' `
    -OutFile (Join-Path $resourceRoot 'kengxxiao-range_table.json')
Invoke-WebRequest 'https://torappu.prts.wiki/gamedata/26-11-06-12-56-09-07186384/excel/range_table.json' `
    -OutFile (Join-Path $resourceRoot 'torappu-26-11-06-range_table.json')
```
