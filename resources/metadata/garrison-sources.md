# 卫戍商店图标资源

`shop-images.json.gz` 是 Gzip 压缩的版本 1 JSON，按干员 ID、策略 ID、装置 ID 或 `coin` 查找 PNG。包内有 161 张干员头像、61 张策略头像、88 张装置图标和 1 个金币图标，大小 4,347,359 字节，SHA-256 为 `9c53b330c1994b18b57b35137d8a6bc963278622e04b2ceefdd96596ccd6ed91`。

- 角色范围取 Torappu 的国服 Android `26-11-13-06-37-23-89286612` 活动配置中 `act3autochess/V3_1/charShopChessDatas` 的 155 条记录，合并当前和备选字段后覆盖全部 156 个角色。额外包含预览所用的 5 个角色。 [Torappu 活动表](https://torappu.prts.wiki/gamedata/26-11-13-06-37-23-89286612/excel/activity_table.json)
- 优先复用 [微风的工具包已有头像库](../../map/SOURCES.md)，补充本地游戏资源库的基础头像。该库仍缺的 6 张按资源 ID 从同版官方 `spritepack/ui_char_avatar_18.ab` 提取，UnityFS SHA-256 为 `567984a5017fdfb3914d6509c2a038912bccb9e465426f61ce60ee854023fa86`。
- 局内商店金币取自同版 `ui/autochess/[uc]autochesscommon.ab` 中的 `s_icon_gold` Sprite。白色三菱形遮罩与局内商店余额截图及 `autochessbattle` 的 `bg_money` 图形一致。WebUI 按金币配色渲染遮罩。来源 UnityFS SHA-256 为 `1ec635ff168261c54e557c183f46e5b3726889ba09a49d900cc3130f096c2825`。 [AssetStudio 仓库说明](https://github.com/arkntools/asset-studio-web/wiki/Repository) · [官方资源清单](https://ak.hycdn.cn/assetbundle/official/Android/assets/26-11-13-06-37-23-89286612/hot_update_list.json)
- 战报表头头像取自同一资源包的策略 Sprite。按 `autoChessData.bandDataDict` 的 `bandIconId` 定位，使用 `bandId` 作为压缩包索引。表头使用带透明通道的 PNG 缩略图。 [Torappu 活动表](https://torappu.prts.wiki/gamedata/26-11-13-06-37-23-89286612/excel/activity_table.json)
- 装置取同版 `autochesscommon.ab` 的 `Arts/ShopItemIcon` 中与 `trapId` 同名的 Sprite，保留 PNG 的透明背景和原始尺寸。按 `trapShopChessDatas` 核对商品和金色变体，普通赛季 116 个商品键、训练 112 个商品键均有图标。装置名称来自同版角色表。 [AssetStudio Web](https://as.arkntools.app/) · [Torappu 活动表](https://torappu.prts.wiki/gamedata/26-11-13-06-37-23-89286612/excel/activity_table.json) · [Torappu 角色表](https://torappu.prts.wiki/gamedata/26-11-13-06-37-23-89286612/excel/character_table.json)

运行时只需要本地包。角色缺图时按精确 ID 查询程序已有头像，仍缺失时显示文字。游戏更新后按对应活动表重新核对角色范围。

当前商品映射随 `game_data/` 从当版官方表生成，干员名称取同版 `character_table`。实时商店优先按当前席位实际选用的干员 ID 匹配本地资源。身份不可用且配置也无唯一映射时，保留商品所在槽位和已采到的价格。

`act3autochess/V3_1_1` 新增的镜匠头像来自官方 Windows 资源 `26-11-27-15-08-30-14016618` 的 `spritepack/ui_char_avatar_18.348298.ab`，按 Sprite 名 `char_4169_caledo` 导出。原包与导出 PNG 的哈希分别登记于 `sources.json` 和 `catalog.json`。
