# 内置资源

干员、敌人、装备头像按原图集完整保留，包括当前页面尚未选用的变体。卫戍策略干员按协议策略 ID 完整收录，每个 ID 均需有对应头像。其他内置装饰图按 Electron 窗口、页面、样式及插件的实际引用收录。

`catalog.json` 登记内置图片。每条记录包含稳定 `id`、相对于本目录的 `path`、原始 `source`、`category`、`mime`、`bytes`、`sha256` 和旧 URL 别名 `legacyUrls`。游戏资源另保留原始 `gameId`。`sources.json` 登记所有输入文件及哈希。图片直接复制或从原 Gzip JSON 解码 Base64，不缩放、不转码。

干员地图头像使用 `operators/<gameId>`。商店头像使用 `operators/shop/<gameId>`，以容纳同 ID 的不同原始版本。敌人使用 `enemies/<gameId>`，商店装置/金币使用 `items/<gameId>`，策略使用 `effects/<gameId>`。商店数据映射单独位于 `game_data/catalogs/garrison_shop_images.json`，不属于图片或插件。

本目录是持续维护的唯一内置图片源。运行 `python tools/verify_builtin_resources.py` 校验全部规范图片与清单，运行同命令加 `--update` 记录有意替换后的图片大小和哈希。两种操作均不需要旧前端文件。`metadata/` 保留图像来源说明和干员原始清单。小微风插件资源由 `plugins/breeze/resources` 独立维护。

`tools/extract_legacy_builtin.py` 用于一次性迁移历史图片。迁移来源移除后，它使用本目录的规范图片、清单和来源记录重建，图片哈希不符时停止。`sources.json` 记录迁移时的原始来源路径和文件哈希。卫戍商品映射统一由 [游戏数据更新入口](../docs/game_data.md#更新) 从当版官方表生成。

用户导入媒体使用可写 `data/art/library.sqlite3`、`files/` 和 `thumbnails/`，与本目录分离。数据库仅存元数据、内容哈希和命名空间引用；桌宠配置/角色/音效绑定独立保存在 `data/plugins/breeze/resources.sqlite3`。旧 `data/pet/resources.sqlite3`、`data/backgrounds/library.sqlite3` 通过只读快照迁移，原库保留。完成标记在文件与配置核验后随事务提交。失败回滚后可重试；最后一个引用删除后回收物理文件。背景原件保留原始字节，静态 WebP 显示和缩略图沿用原有行为。

Electron 发行版通过绝对路径环境变量 `BREEZE_ART_ROOT` 指向单份只读 `resources/art/`，通过 `BREEZE_PLUGIN_ROOT` 指向 `resources/plugins/`。未设置时使用上述源码布局。游戏映射继续由 sidecar 的 bundle 根解析 `game_data/`，不随图片或插件根覆盖而变化。

## 游戏资源快照

`snapshots/bundled.json` 是发行版总清单。清单按区服、游戏客户端和热更版本定位，
以包内文件的 SHA-256 和大小锁定地图视觉、关卡路线、游戏资料及离线播放包。
部署包保留原版数据的上游提交，Tomimi 播放包记录每个配置能否与部署包的地块键平面对照。
这种对照不证明该配置与当前游戏热更的数值或路线相同。

地图素材生成入口为 `python -m tools.build_map_visuals <Unity Editor/Catalog 目录> --revision <源码修订>`。
它沿用 Unity 的地块符号与装置索引，将 PNG 无损转为 WebP，保留图集和来源哈希。
装置图含游戏图标、模型和 Spine 截图以及机制标记。UI 通过游戏 ID 和快照查询图集。

修改游戏数据或资源后执行 `python -m tools.build_resource_snapshot --revision <修订号>`，
再通过 `python -m tools.build_resource_snapshot --verify` 检查清单和可读性。
使用 `--export <文件.zip>` 导出可从「设置 → 版本信息 → 资源版本」导入的 ZIP。
已知目标机器有基线清单时，可带 `--base <基线清单.json>` 只导出变化的文件。
工具包以哈希保留所需内容，导入后可以安排下次启动启用或回滚。
用户保存的带快照部署预设继续引用当时的资源，平台采集配置由原有指纹和数据目录选择。
