"""Validation at the boundary of the local pet resource API."""
import base64
import binascii
import io
import math
import re
import wave
import xml.etree.ElementTree as ET
from urllib.parse import urlsplit



def decode_media(value: object, types: set[str], max_bytes: int) -> tuple[str, bytes]:
    if not isinstance(value, str):
        raise ValueError("需要 base64 媒体数据")
    header, split, payload = value.partition(",")
    mime = header.removeprefix("data:").removesuffix(";base64")
    if not split or header != f"data:{mime};base64" or mime not in types:
        raise ValueError("媒体格式不受支持")
    if not 0 < len(payload) <= 4 * ((max_bytes + 2) // 3):
        raise ValueError("媒体文件过大或为空")
    try:
        data = base64.b64decode(payload, validate=True)
    except (ValueError, binascii.Error) as error:
        raise ValueError("媒体编码无效") from error
    if not 0 < len(data) <= max_bytes:
        raise ValueError("媒体文件过大或为空")
    if mime == "audio/wav":
        try:
            with wave.open(io.BytesIO(data), "rb") as audio:
                frames = audio.getnframes()
                frame_size = audio.getsampwidth() * audio.getnchannels()
                if (not frames or frames * frame_size > len(data) or
                        not 1 <= audio.getframerate() <= 384000 or
                        len(audio.readframes(frames)) != frames * frame_size):
                    raise ValueError("无效的 WAV 数据")
        except (wave.Error, EOFError, OSError) as error:
            raise ValueError("无法读取 WAV 文件") from error
    else:
        # Keep ordinary worktable startup independent of image codec initialization.
        from PIL import Image

        try:
            with Image.open(io.BytesIO(data), formats=("PNG", "JPEG", "GIF", "WEBP")) as image:
                if Image.MIME.get(image.format) != mime or image.width * image.height > 16_777_216:
                    raise ValueError("图片格式或尺寸无效")
                image.verify()
        except (SyntaxError, OSError, Image.DecompressionBombError) as error:
            raise ValueError("无法读取图片") from error
    return mime, data


SVG_TAGS = {"path", "ellipse", "circle", "rect", "polygon", "polyline", "g"}
SVG_ATTRS = set("d points cx cy r rx ry x y width height fill stroke stroke-width stroke-dasharray "
                "stroke-linejoin stroke-linecap transform opacity fill-opacity stroke-opacity".split())


def safe_svg(code: object) -> str:
    if not isinstance(code, str) or len(code) > 8000:
        raise ValueError("SVG 代码无效或过长")
    if not code.strip():
        return ""
    if "<!" in code or "<?" in code:
        raise ValueError("SVG 不支持文档声明")
    try:
        root = ET.fromstring("<g>" + code + "</g>")
    except ET.ParseError as error:
        raise ValueError("SVG 格式无效") from error
    # Editors accept a path fragment or a complete SVG document. Keep its geometry
    # only; namespace declarations and the outer viewport come from the renderer.
    for elem in root.iter():
        elem.tag = elem.tag.removeprefix("{http://www.w3.org/2000/svg}")
    if len(root) == 1 and root[0].tag == "svg":
        root = root[0]
    for elem in list(root.iter())[1:]:
        if elem.tag not in SVG_TAGS or (elem.text or "").strip() or (elem.tail or "").strip():
            raise ValueError("SVG 只能包含图形元素")
        for key, value in elem.attrib.items():
            if (key not in SVG_ATTRS or not re.fullmatch(r"[a-zA-Z0-9#(),.%+\s-]*", value)
                    or "url" in value.lower() or "expression" in value.lower()):
                raise ValueError("SVG 包含不支持的属性")
    return "".join(ET.tostring(child, encoding="unicode") for child in root)


def validate_tree(obj: object, depth: int = 0) -> None:
    """Reject executable markup, oversized trees, and unsafe link schemes at rest."""
    if depth > 32:
        raise ValueError("配置嵌套过深")
    if isinstance(obj, dict):
        if len(obj) > 1024:
            raise ValueError("字段过多")
        for key, value in obj.items():
            if len(key) > 128 or key in {"__proto__", "constructor", "prototype"}:
                raise ValueError("配置字段无效")
            if key == "svgCode":
                obj[key] = safe_svg(value)
            elif key in {"url", "href", "src"} and isinstance(value, str) and value:
                scheme = urlsplit(value).scheme.lower()
                if (scheme not in {"", "http", "https"} or value.startswith(("//", "\\")) or
                        any(ord(char) < 32 for char in value)):
                    raise ValueError("链接不受支持")
            else:
                validate_tree(value, depth + 1)
    elif isinstance(obj, list):
        if len(obj) > 8192:
            raise ValueError("配置项目过多")
        for item in obj:
            validate_tree(item, depth + 1)
    elif isinstance(obj, float) and not math.isfinite(obj):
        raise ValueError("无效数值")
    elif isinstance(obj, str) and len(obj) > 65536:
        raise ValueError("配置文字过长")


def number(value: object, fallback: float, low: float, high: float) -> float:
    candidate = value if type(value) in {float, int} else fallback
    return round(min(high, max(low, candidate)), 3)


def color(value: object, fallback: str) -> str:
    if isinstance(value, str) and (value in {"transparent", "none"} or re.fullmatch(
            r"#[0-9a-fA-F]{3}(?:[0-9a-fA-F]{3})?|rgba?\(\s*\d{1,3}\s*,\s*\d{1,3}\s*,\s*\d{1,3}\s*(?:,\s*(?:0|1|0?\.\d+)\s*)?\)", value)):
        return value
    return fallback


def clean_paint(source: dict) -> dict:
    dash = source.get("dash", "0")
    return dict(bgOn=source.get("bgOn") is not False, bg=color(source.get("bg"), "#FFF8ED"),
                bgAlpha=number(source.get("bgAlpha"), 1, 0, 1), lineOn=source.get("lineOn") is not False,
                line=color(source.get("line"), "#503735"), lineW=number(source.get("lineW"), 18, 0, 120),
                lineAlpha=number(source.get("lineAlpha"), 1, 0, 1), dashOn=source.get("dashOn") is True,
                dash=dash[:40] if isinstance(dash, str) and re.fullmatch(r"[0-9][0-9.,\s]*", dash) else "0",
                cap=source.get("cap") if source.get("cap") in ("butt", "square", "round") else "round",
                join=source.get("join") if source.get("join") in ("miter", "bevel", "round") else "round")


def normalize_frame(source: dict, ordinal: int, created: int, fallback_id: str) -> dict:
    def mapping(value):
        return value if isinstance(value, dict) else {}

    def text(value, limit):
        return value[:limit].strip() if isinstance(value, str) else ""

    safe = mapping(source.get("safe"))
    width = number(safe.get("w"), 646, 40, 1026)
    height = number(safe.get("h"), 400, 40, 700)
    slots = {}
    for name in ("big", "small1", "small2"):
        slot = mapping(mapping(source.get("slots")).get(name))
        slots[name] = dict(dx=number(slot.get("dx"), 0, -1026, 1026),
                           dy=number(slot.get("dy"), 0, -700, 700),
                           scale=number(slot.get("scale"), 1, .2, 4),
                           kind="image" if slot.get("kind") == "image" else "svg",
                           svgPreset=slot.get("svgPreset") if slot.get("svgPreset") in (
                               "roundrect", "zigzag", "custom") else "classic",
                           svgCode=slot.get("svgCode", ""), imgId=text(slot.get("imgId"), 64),
                           imgScale=number(slot.get("imgScale"), 1, .1, 6),
                           imgOpacity=number(slot.get("imgOpacity"), 1, 0, 1),
                           paint=clean_paint(mapping(slot.get("paint"))))
        if name != "big":
            slots[name]["on"] = slot.get("on") is not False
    return dict(id=text(source.get("id"), 64) or fallback_id,
                name=text(source.get("name"), 24) or f"泡泡框{ordinal + 1}",
                builtin=source.get("builtin") is True,
                pinned=round(number(source.get("pinned"), 0, 0, 9999)),
                createdAt=round(number(source.get("createdAt"), created, 0, 10**15)),
                textColor=color(source.get("textColor"), ""),
                safe=dict(x=number(safe.get("x"), 190, 0, 1026-width),
                          y=number(safe.get("y"), 90, 0, 700-height), w=width, h=height), slots=slots)


def normalize_item_frames(value: object) -> None:
    if isinstance(value, list):
        for item in value:
            normalize_item_frames(item)
    elif isinstance(value, dict):
        if "frameId" in value:
            if isinstance(value["frameId"], str):
                value["frameId"] = value["frameId"][:64]
            else:
                value.pop("frameId")
        if "frameOverride" in value:
            override = value.pop("frameOverride")
            clean = {}
            if isinstance(override, dict):
                for slot, raw in override.items():
                    if slot in ("big", "small1", "small2") and isinstance(raw, dict):
                        paint = clean_paint(raw)
                        clean[slot] = {key: paint[key] for key in raw if key in paint}
            if clean:
                value["frameOverride"] = clean
        for key in ("options", "item"):
            if key in value:
                normalize_item_frames(value[key])
