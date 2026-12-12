# 敌人头像

`enemy-portraits.json.gz` 是本地 Gzip 压缩的版本 1 JSON，按游戏敌人 ID 索引 WebP。包含 1,855 张从国服 Android `26-11-13-06-37-23-89286612` 的 `spritepack/icon_enemies_0.ab` 至 `icon_enemies_6.ab` 提取的 Sprite。文件大小为 6,022,377 字节，SHA-256 为 `caa5567ba7afc1bead67b8d1f45d7d738c288b9e2a8814113a95ec26562fa977`。七个 AssetBundle 的 ZIP 校验和内层 MD5 均与官方清单一致。 [AssetStudio 仓库说明](https://github.com/arkntools/asset-studio-web/wiki/Repository) · [官方资源清单](https://ak.hycdn.cn/assetbundle/official/Android/assets/26-11-13-06-37-23-89286612/hot_update_list.json)

用同版敌人图鉴核对了资源 ID，1,836 个图鉴条目中有 1,818 个与 Sprite 精确匹配。无对应 Sprite 的记录保留名称文字。图像以最长边 40 像素的透明缩略图保存，在名称列以 40 像素显示。 [Torappu 敌人图鉴](https://torappu.prts.wiki/gamedata/26-11-13-06-37-23-89286612/excel/enemy_handbook_table.json)

工具包现行图片目录补入了 19 个缺图 ID。优先匹配 Tomimi 的敌人 ID，其余按游戏图鉴唯一名称核对 PRTS 敌人头像。各缩略图和原始来源的哈希分别记录在内置目录和来源清单中。 [Tomimi 敌人头像](https://github.com/tanch-p/tomimi-dev/tree/caef12ff68ec7e4825c258748dda07db3ec9bca3/static/images/enemy_icons) · [PRTS 敌人头像](https://prts.wiki/w/分类:敌人头像)
