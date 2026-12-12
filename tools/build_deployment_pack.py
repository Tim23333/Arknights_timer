"""Build the offline placement catalog from local ArknightsGameData/GameResource checkouts."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
PACK = "simulator/deployment.zip"
ASSET_DIR = "images/deployment"
CELL, COLUMNS, PAGE = 36, 16, 256
FACING = {"UP": 0, "RIGHT": 1, "DOWN": 2, "LEFT": 3}
STAT_KEYS = ("characterLimit", "maxLifePoint", "initialCost", "maxCost", "costIncreaseTime",
             "isTrainingLevel", "isHardTrainingLevel")


def read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def encoded(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def version_url(root: Path, repo: str) -> str:
    commit = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
    return f"https://github.com/{repo}/tree/{commit}"


def stage_names(excel: Path) -> dict:
    rows = [*read(excel / "stage_table.json")["stages"].items()]
    for topic in read(excel / "roguelike_topic_table.json")["details"].values():
        rows.extend((topic.get("stages") or {}).items())
    aliases = {}
    for stage_id, row in rows:
        for path in [row.get("levelId"), *(row.get("levelReplaceIds") or [])]:
            if path:
                aliases.setdefault(path.lower(), []).append((stage_id, row))
    return aliases


def projects(excel: Path, assets: Path) -> tuple[dict, set[str]]:
    chars = read(excel / "character_table.json")
    chars.update(read(excel / "char_patch_table.json")["patchChars"])
    skills = read(excel / "skill_table.json")
    enemy_names = {key: row["name"] for key, row in
                   read(excel / "enemy_handbook_table.json")["enemyData"].items() if row.get("name")}
    portrait_root = ROOT / "resources/images/operators"
    units, skill_data, icons = {}, {}, set()
    for key, row in chars.items():
        can_deploy = row.get("position") in {"MELEE", "RANGED", "ALL"}
        if (not can_deploy and not key.startswith(("token_", "trap_"))) or not row.get("phases"):
            continue
        config = []
        for slot in row.get("skills") or []:
            skill_id = slot.get("skillId")
            skill = skills.get(skill_id)
            if not skill or skill.get("hidden") or not skill.get("levels"):
                continue
            icon = skill.get("iconId") or skill_id
            icon = icon if (assets / f"skill_icon_{icon}.png").is_file() else None
            if icon:
                icons.add(icon)
            levels = skill["levels"]
            skill_data[skill_id] = {
                "name": levels[0]["name"], "icon": icon,
                "ranges": [level.get("rangeId") for level in levels],
            }
            unlock = (slot.get("unlockCond") or {}).get("phase", "PHASE_0")
            config.append([skill_id, int(unlock[-1]), slot.get("overrideTokenKey")])
        tokens = list((row.get("displayTokenDict") or {}).keys())
        fallback = row.get("tokenKey")
        if fallback and fallback not in tokens:
            tokens.append(fallback)
        icon = key if (portrait_root / f"{key}.png").is_file() else None
        units[key] = {
            "name": row["name"], "search": [row.get("appellation"), row.get("displayNumber")],
            "profession": row.get("profession"), "position": row["position"],
            "rarity": int(row.get("rarity", "TIER_1")[-1]),
            "phases": [phase.get("rangeId") for phase in row["phases"]],
            "skills": config, "tokens": tokens, "portrait": icon,
            "recruitable": can_deploy and key.startswith("char_") and not row.get("isNotObtainable"),
        }
    return {"units": units, "skills": skill_data, "enemyNames": enemy_names,
            "ranges": read(excel / "range_table.json")}, icons


def icon_atlas(icons: set[str], assets: Path) -> tuple[dict, dict]:
    references, output = {}, {}
    ordered = sorted(icons)
    for offset in range(0, len(ordered), PAGE):
        page = ordered[offset:offset + PAGE]
        rows = (len(page) + COLUMNS - 1) // COLUMNS
        path = f"{ASSET_DIR}/skills-{offset // PAGE + 1}.webp"
        atlas = Image.new("RGBA", (COLUMNS * CELL, rows * CELL))
        for index, key in enumerate(page):
            x, y = index % COLUMNS, index // COLUMNS
            with Image.open(assets / f"skill_icon_{key}.png") as source:
                icon = source.convert("RGBA")
                icon.thumbnail((CELL, CELL), Image.Resampling.LANCZOS)
                atlas.paste(icon, (x * CELL + (CELL - icon.width) // 2, y * CELL + (CELL - icon.height) // 2))
            references[key] = [offset // PAGE + 1, x, y, rows]
        dest = ROOT / "resources" / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        atlas.save(dest, lossless=True, method=6)
        output[path] = dest
    return references, output


def positions(rows: list | None) -> list:
    return [point for point in rows or [] if isinstance(point, dict) and "row" in point and "col" in point]


def phase_index(phase: str | int | None) -> int:
    if isinstance(phase, int):
        return phase
    return int(phase[-1]) if phase and phase[-1].isdigit() else 0


def level_board(data: dict) -> dict | None:
    source = data.get("mapData") or {}
    tiles, grid = source.get("tiles"), source.get("map")
    if not tiles or not grid or not grid[0] or any(len(line) != len(grid[0]) for line in grid):
        return None
    filtered = [{key: tile[key] for key in ("tileKey", "heightType", "buildableType", "passableMask", "blackboard",
                                            "playerSideMask", "advancedBuildableMask") if tile.get(key) is not None}
                for tile in tiles]
    if any(not isinstance(index, int) or not 0 <= index < len(tiles) for line in grid for index in line):
        return None
    return {"map": grid, "tiles": filtered, "noDeploy": positions(data.get("tilesDisallowToLocate"))}


def predefines(data: dict | None) -> dict:
    fixed, cards = [], []
    for category in ("character", "token"):
        for row in (data or {}).get(category + "Insts") or []:
            key = (row.get("inst") or {}).get("characterKey")
            if key and positions([row.get("position")]):
                fixed.append({"unit": key, **row["position"], "alias": row.get("alias"),
                              "facing": FACING.get(row.get("direction")), "hidden": bool(row.get("hidden")),
                              "phase": phase_index(row["inst"].get("phase")),
                              "skillIndex": row.get("skillIndex"), "level": row.get("mainSkillLvl")})
        for row in (data or {}).get(category + "Cards") or []:
            key = (row.get("inst") or {}).get("characterKey")
            if key and not row.get("hidden"):
                cards.append({"unit": key, "count": row.get("initialCnt")})
    return {"fixed": fixed, "cards": cards}


def spawn_waves(waves: list | None) -> list:
    result = []
    for wave in waves or []:
        fragments = []
        for fragment in wave.get("fragments") or []:
            actions = []
            for action in fragment.get("actions") or []:
                if not action.get("key") or action.get("actionType") != "SPAWN":
                    continue
                actions.append({key: action[key] for key in ("key", "routeIndex", "count", "interval", "preDelay",
                    "hiddenGroup", "randomSpawnGroupKey", "randomSpawnGroupPackKey", "blockFragment")
                    if action.get(key) is not None})
            fragments.append({"preDelay": fragment.get("preDelay"), "actions": actions})
        result.append({"preDelay": wave.get("preDelay"), "postDelay": wave.get("postDelay"),
                       "wait": wave.get("maxTimeWaitingForNextWave"), "fragments": fragments})
    return result


def route_data(rows: list | None) -> list:
    return [None if not route or not route.get("startPosition") or not route.get("endPosition") else {
        key: route[key] for key in ("motionMode", "allowDiagonalMove", "startPosition",
                                   "endPosition", "checkpoints") if key in route
    } for route in rows or []]


def level(data: dict) -> dict | None:
    board = level_board(data)
    if not board:
        return None
    hard = predefines(data.get("hardPredefines"))
    return {**board, "options": {key: data["options"][key] for key in STAT_KEYS if key in (data.get("options") or {})},
            "exclude": data.get("excludeCharIdList") or [], "normal": predefines(data.get("predefines")),
            "hard": hard if hard["fixed"] or hard["cards"] else None,
            "runes": data.get("runes") or [], "optionalRunes": data.get("optionalRunes") or [],
            "routes": route_data(data.get("routes")), "extraRoutes": route_data(data.get("extraRoutes")),
            "waves": spawn_waves(data.get("waves")), "branches": {
                key: spawn_waves([{"fragments": branch["phases"]}])[0]["fragments"]
                for key, branch in (data.get("branches") or {}).items() if branch.get("phases")}}


def write_member(archive: ZipFile, name: str, value: object) -> None:
    archive.writestr(ZipInfo(name), encoded(value), compress_type=ZIP_DEFLATED, compresslevel=9)


def build(gamedata: Path, resources: Path) -> None:
    excel = gamedata / "zh_CN/gamedata/excel"
    levels = excel.parent / "levels"
    catalog, icons = projects(excel, resources / "skill")
    catalog["icons"], assets = icon_atlas(icons, resources / "skill")
    sources = [version_url(gamedata, "Kengxxiao/ArknightsGameData"),
               version_url(resources, "yuanyan3060/ArknightsGameResource")]
    names = stage_names(excel)
    stages = []
    pack = ROOT / "resources" / PACK
    pack.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=pack.parent, prefix='.deployment-') as scratch:
        temporary = Path(scratch) / 'deployment.zip'
        with ZipFile(temporary, "w") as archive:
            for file in sorted(levels.rglob("level_*.json")):
                path = file.relative_to(levels).with_suffix("").as_posix().lower()
                data = level(read(file))
                if not data:
                    continue
                aliases = names.get(path, [])
                name = aliases[0][1] if aliases else {}
                stages.append({"path": path, "id": aliases[0][0] if aliases else file.stem,
                               "aliases": [key for key, _ in aliases[1:]],
                               "name": name.get("name") or file.stem, "code": name.get("code") or ""})
                write_member(archive, f"levels/{path}.json", data)
            write_member(archive, "stages.json", {"version": 1, "sources": sources, "stages": stages})
            write_member(archive, "operators.json", catalog)
        temporary.replace(pack)
    register({PACK: pack, **assets}, sources)
    print(f"{len(stages)} stage boards, {len(catalog['units'])} units, {len(icons)} icons, "
          f"{sum(p.stat().st_size for p in [pack, *assets.values()]):,} bytes")


def register(files: dict, sources: list) -> None:
    manifest = ROOT / "resources/catalog.json"
    ledger = ROOT / "resources/sources.json"
    catalog, origin = read(manifest), read(ledger)
    catalog["entries"] = [row for row in catalog["entries"] if row["path"] not in files]
    origin["files"] = [row for row in origin["files"] if row["path"].removeprefix("resources/") not in files]
    for path, file in files.items():
        data = file.read_bytes()
        fields = {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        source = sources[0 if path == PACK else 1]
        suffix = Path(path).suffix
        catalog["entries"].append({"id": "deployment/" + Path(path).stem, "path": path, "source": source,
            "category": "deployment", "mime": "application/zip" if suffix == ".zip" else "image/webp",
            **fields, "legacyUrls": []})
        origin["files"].append({"path": "resources/" + path, **fields, "derivedFrom": source})
    for path, value in ((manifest, catalog), (ledger, origin)):
        path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\r\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("gamedata", type=Path)
    parser.add_argument("resources", type=Path)
    args = parser.parse_args()
    build(args.gamedata, args.resources)
