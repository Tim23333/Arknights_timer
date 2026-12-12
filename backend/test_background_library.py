"""Exercise the Electron wallpaper API through an isolated loopback server."""

import io
import json
import struct
import zlib
from contextlib import contextmanager
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import pytest
from PIL import Image

from backend.app.services.garrison_report_store import GarrisonReportStore
from backend.app.services.webui_server import WebUiServer


STATE = "/api/background/state"
SETTINGS = "/api/background/settings"


@contextmanager
def wallpaper_server(root, *, report_store=None):
    server = WebUiServer(
        lambda: {}, lambda: {}, lambda *_: {}, lambda *_: {}, lambda *_: "",
        background_root=root, report_store=report_store,
    )
    try:
        yield server.start().rstrip("/")
    finally:
        server.stop()


def request(origin, path, *, data=None, headers=None):
    req = Request(origin + path, data=data, headers=headers or {})
    try:
        with urlopen(req, timeout=5) as response:
            return response.status, response.read(), response.headers
    except HTTPError as error:
        with error:
            return error.code, error.read(), error.headers


def state(origin, *, history=False):
    path = STATE + ("?history=1" if history else "")
    status, data, _ = request(origin, path)
    assert status == 200, data
    return json.loads(data)


def settings(origin, **payload):
    return request(origin, SETTINGS, data=json.dumps(payload).encode(),
                   headers={"Content-Type": "application/json"})


def upload(origin, data, name="墙纸.png"):
    path = "/api/background/upload?" + urlencode({"name": name})
    return request(origin, path, data=data, headers={"Content-Type": "application/octet-stream"})


def picture(color, *, fmt="PNG", size=(512, 256)):
    with io.BytesIO() as stream:
        Image.new("RGB", size, color).save(stream, format=fmt)
        return stream.getvalue()


def png_with_oversized_header():
    data = bytearray(picture((5, 6, 7)))
    # Change the IHDR dimensions with a valid checksum. It is rejected before
    # decode, so testing the pixel limit never allocates the oversized bitmap.
    struct.pack_into(">II", data, 16, 8000, 5000)
    struct.pack_into(">I", data, 29, zlib.crc32(data[12:29]))
    return bytes(data)


def accepted(result):
    status, data, _ = result
    assert 200 <= status < 300, data
    return json.loads(data)


def test_selected_wallpaper_and_zero_opacity_survive_backend_restart(tmp_path):
    with wallpaper_server(tmp_path) as origin:
        initial = state(origin)
        assert initial["current"] is None
        assert initial["opacity"] == 35
        assert "history" not in initial
        assert state(origin, history=True)["history"] == []

        applied = accepted(upload(origin, picture((77, 40, 19))))
        current = applied["current"]
        assert current["name"] == "墙纸.png"
        assert [entry["id"] for entry in applied["history"]] == [current["id"]]
        assert accepted(settings(origin, action="opacity", opacity=0))["opacity"] == 0

    with wallpaper_server(tmp_path) as origin:
        restored = state(origin, history=True)
        assert restored["opacity"] == 0
        assert restored["current"]["id"] == current["id"]
        sizes = []
        for variant in ("url", "thumbnail"):
            status, data, headers = request(origin, restored["current"][variant])
            assert status == 200
            assert headers["Content-Type"].startswith("image/")
            assert headers["X-Content-Type-Options"] == "nosniff"
            with Image.open(io.BytesIO(data)) as image:
                image.load()
                sizes.append(image.size)
        assert sizes[0] == (512, 256)
        assert sizes[1][0] < sizes[0][0]


def test_history_reuse_eviction_and_default_reset(tmp_path):
    with wallpaper_server(tmp_path) as origin:
        def add(index):
            color = (index * 21, 10, 200)
            return accepted(upload(origin, picture(color), f"背景 {index}.png"))["current"]

        originals = [add(index) for index in range(10)]
        reused = add(0)
        assert reused["id"] == originals[0]["id"]
        assert len(state(origin, history=True)["history"]) == 10

        added = add(10)
        recent = state(origin, history=True)["history"]
        assert [entry["id"] for entry in recent] == [
            added["id"], originals[0]["id"],
            *(entry["id"] for entry in reversed(originals[2:])),
        ]
        assert request(origin, originals[1]["url"])[0] == 404
        assert request(origin, originals[1]["thumbnail"])[0] == 404

        selected = accepted(settings(origin, action="select", id=originals[4]["id"]))
        assert selected["current"]["id"] == originals[4]["id"]
        assert selected["history"][0]["id"] == originals[4]["id"]
        accepted(settings(origin, action="opacity", opacity=100))
        reset = accepted(settings(origin, action="reset"))
        assert reset["current"] is None
        assert reset["opacity"] == 35
        assert reset["history"] == selected["history"]


@pytest.mark.parametrize("fmt", ["JPEG", "BMP", "WEBP"])
def test_supported_formats_are_served_as_decodable_assets(tmp_path, fmt):
    with wallpaper_server(tmp_path) as origin:
        asset = accepted(upload(origin, picture((40, 100, 30), fmt=fmt), "图像." + fmt.lower()))
        status, data, _ = request(origin, asset["current"]["url"])
        assert status == 200
        with Image.open(io.BytesIO(data)) as image:
            image.load()
            assert image.size == (512, 256)


def test_animated_gif_uses_a_single_frame(tmp_path):
    frames = [Image.new("RGB", (64, 64), color) for color in ("red", "blue")]
    with io.BytesIO() as stream:
        frames[0].save(stream, format="GIF", save_all=True, append_images=frames[1:],
                       duration=100, loop=0)
        data = stream.getvalue()
    with wallpaper_server(tmp_path) as origin:
        asset = accepted(upload(origin, data, "动画.gif"))["current"]
        status, output, _ = request(origin, asset["url"])
        assert status == 200
        with Image.open(io.BytesIO(output)) as image:
            assert image.n_frames == 1
            red, green, blue = image.convert("RGB").getpixel((32, 32))
            assert red > 220 and max(green, blue) < 35


def test_rejected_updates_leave_the_active_background_intact(tmp_path):
    with wallpaper_server(tmp_path) as origin:
        accepted(upload(origin, picture((100, 20, 10))))
        before = state(origin, history=True)
        assert 400 <= upload(origin, b"<svg/>", "misleading.png")[0] < 500
        assert upload(origin, picture((40, 23, 0))[:55])[0] == 400
        outcome, message, _ = upload(origin, png_with_oversized_header())
        assert outcome == 400
        assert "像素过多" in json.loads(message)["error"]
        assert 400 <= settings(origin, action="select", id="missing")[0] < 500
        for invalid in (True, "25", -1, 101):
            assert settings(origin, action="opacity", opacity=invalid)[0] == 400
        rejected = request(origin, SETTINGS, data=b'{"action":"reset"}',
                           headers={"Content-Type": "application/json",
                                    "Origin": "https://example.invalid"})
        assert rejected[0] == 403
        assert state(origin, history=True) == before


def test_wallpaper_upload_cannot_name_files_or_modify_garrison_reports(tmp_path):
    reports = GarrisonReportStore(tmp_path / "garrison" / "reports")
    session = "f" * 32
    reports.save({"captureSessionId": session, "rounds": {},
                  "players": {"1": "回放玩家"}}, finished=True)
    original = reports.read(session, include_shop=False)
    assert original and original["captureSessionId"] == session
    database = reports.archive.path.read_bytes()
    background_root = tmp_path / "backgrounds"
    with wallpaper_server(background_root, report_store=reports) as origin:
        assert state(origin)["current"] is None
        asset = accepted(upload(origin, picture((55, 22, 49)),
                                f"../garrison\\reports/{session}.json"))["current"]
        assert asset["name"] == f"{session}.json"
        assert request(origin, asset["url"])[0] == 200
        invalid_path = "/api/background/image?" + urlencode({"id": f"../garrison/reports/{session}.json"})
        assert request(origin, invalid_path)[0] == 404
        accepted(settings(origin, action="reset"))
        status, report, _ = request(origin, f"/api/garrison/reports/{session}")
        assert status == 200
        assert json.loads(report) == original
    assert reports.read(session, include_shop=False) == original
    assert reports.archive.path.read_bytes() == database

@pytest.mark.parametrize("writing", [False, True])
def test_corrupt_art_database_returns_storage_code(tmp_path, writing):
    (tmp_path / "library.sqlite3").write_bytes(b"broken sqlite")
    with wallpaper_server(tmp_path) as origin:
        status, data, _ = settings(origin, action="reset") if writing else request(origin, STATE)
        assert status == 500
        assert json.loads(data)['code'] == 'STORAGE.READ_FAILED'
        assert (tmp_path / "library.sqlite3").read_bytes() == b"broken sqlite"
