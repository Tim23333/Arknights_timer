"""Exercise the desktop pet through the production HTTP transport and real disk."""
import base64
import io
import json
import wave
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest
from PIL import Image

from backend.app.services.webui_server import WebUiServer


def start(root):
    server = WebUiServer(lambda: {}, lambda: {}, lambda *_: {}, lambda *_: {},
                         lambda *_: '', pet_root=root)
    server.start()
    return server


def call(server, endpoint, body=None, method=None):
    request = Request(server.url + 'api/pet/' + endpoint,
                      data=json.dumps(body).encode() if body is not None else None,
                      headers={'Content-Type': 'application/json'}, method=method)
    try:
        response = urlopen(request, timeout=5)
    except HTTPError as error:
        response = error
    with response:
        raw = response.read()
        return response.status, json.loads(raw) if 'json' in response.headers['Content-Type'] else raw


def media(kind, raw):
    return f'data:{kind};base64,' + base64.b64encode(raw).decode()


def png():
    stream = io.BytesIO()
    Image.new('RGB', (12, 12)).save(stream, format='PNG')
    return stream.getvalue()


def wav():
    stream = io.BytesIO()
    with wave.open(stream, 'wb') as handle:
        handle.setparams((1, 2, 8000, 10, 'NONE', ''))
        handle.writeframes(bytes(20))
    return stream.getvalue()


@pytest.fixture
def server(tmp_path):
    instance = start(tmp_path)
    yield instance
    instance.stop()


def test_roles_gallery_isolation_and_restart(tmp_path):
    server = start(tmp_path)
    try:
        _, roles = call(server, 'roles.json', {'name': '小微风二号', 'image': media('image/png', png())}, 'PUT')
        role = next(r for r in roles['roles'] if r['id'] != 'default')
        assert role['url'].startswith('/api/pet/')
        assert call(server, role['url'][9:]) == (200, png())
        call(server, 'role-pin.json', dict(id=role['id'], pinned=True))
        assert call(server, 'roles.json')[1]['roles'][0]['id'] == role['id']
        _, imgs = call(server, 'bubble-img-upload.json', dict(action='upload', name='图', data=media('image/png', png())))
        img = next(r for r in imgs['images'] if r['name'] == '图')
        assert call(server, 'bubble-img.png?id=' + img['id']) == (200, png())
        assert call(server, 'role-image.png?id=' + img['id'])[0] == 404
        assert call(server, 'role-delete.json', {'id': 'default'})[0] == 400
    finally:
        server.stop()
    server = start(tmp_path)
    try:
        assert call(server, role['url'][9:]) == (200, png())
        assert call(server, 'bubble-img-upload.json', {'action': 'delete', 'id': img['id']})[0] == 200
        assert call(server, 'bubble-img.png?id=' + img['id'])[0] == 404
    finally:
        server.stop()


def test_audio_group_lifecycle_and_empty_slot(server):
    _, result = call(server, 'audio.json', dict(action='upload-fragment', name='甲', audio=media('audio/wav', wav())))
    fid = result['id']
    assert call(server, 'audio-fragment?id=' + fid) == (200, wav())
    _, result = call(server, 'audio.json', dict(action='save-group', name='组合', press=fid, release=''))
    group = next(g for g in result['groups'] if not g['preset'])
    assert call(server, 'sound/press.mp3?set=' + group['id']) == (200, wav())
    assert call(server, 'sound/release.mp3?set=' + group['id'])[0] == 204
    call(server, 'audio.json', dict(action='pin-group', id=group['id'], pinned=True))
    assert call(server, 'audio.json')[1]['groups'][0]['id'] == group['id']
    call(server, 'audio.json', dict(action='delete-fragment', id=fid))
    assert call(server, 'audio-fragment?id=' + fid)[0] == 404
    assert call(server, 'audio.json', dict(action='delete-fragment', id='ya1'))[0] == 400


def test_config_and_invalid_inputs(server):
    for i in range(2):
        assert call(server, 'size.json', dict(scale=1.2, vol=.45, sound=False))[0] == 200
    assert call(server, 'size.json')[1]['vol'] == .45
    assert call(server, 'bubble.json')[1]['config'] is None
    conf = dict(items=[{'kind': 'choice', 'options': []}], lib=[{'id': 'a'}], tapAdvance=True)
    assert call(server, 'bubble.json', conf)[1]['config']['lib'] == conf['lib']
    assert call(server, 'roles.json', {'image': media('image/png', b'not an image')})[0] == 400
    assert call(server, 'audio.json', {'action': 'upload-fragment', 'audio': media('audio/wav', b'not wav')})[0] == 400
    assert call(server, 'role-image.png?id=../../other')[0] == 404
    assert call(server, 'bubble.json', {'items': [], 'lib': [{'url': 'javascript:alert(1)'}]})[0] == 400
    assert call(server, 'balance.json')[0] == 404
    assert call(server, 'wait.json')[0] == 404


def test_parallel_role_writes_preserve_every_insert(server):
    def upload(i):
        return call(server, 'roles.json', dict(name=str(i), image=media('image/png', png())))[0]
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(upload, range(8))) == [200] * 8
    assert len(call(server, 'roles.json')[1]['roles']) == 9


def test_migration_is_atomic_and_cannot_replace_existing_user_data(server):
    imported = dict(size=dict(scale=1.4), role={'name': '导入', 'image': media('image/png', png()), 'selected': True},
                    audio=dict(press={'name': '短音', 'audio': media('audio/wav', wav())}, release=None),
                    bubble=dict(items=[{'text': '你好'}], lib=[]))
    assert call(server, 'status.json')[1]['configured'] is False
    invalid = dict(imported, audio=dict(press={'name': '坏音频', 'audio': 'bad'}))
    assert call(server, 'import-legacy.json', invalid)[0] == 400
    assert not call(server, 'status.json')[1]['configured']
    assert len(call(server, 'roles.json')[1]['roles']) == 1
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: call(server, 'import-legacy.json', imported), range(2)))
    assert sorted(result[0] for result in results) == [200, 409]
    role_id = next(data['roleId'] for status, data in results if status == 200)
    assert call(server, 'role-image.png?id=' + role_id) == (200, png())
    saved = call(server, 'size.json')[1]
    assert call(server, 'sound/press.mp3?set=' + saved['soundSet']) == (200, wav())
    assert call(server, 'bubble.json')[1]['config']['items'] == imported['bubble']['items']
    assert call(server, 'status.json')[1]['configured'] is True


def test_frames_palette_and_queue_roundtrip_and_svg_rejection(server):
    frames = [{'id': 'a', 'name': '甲', 'pinned': 2, 'slots': {
        'big': {'svgPreset': 'custom', 'svgCode': '<path d="M0 0 L20 20" fill="#fff"/>',
                'paint': {'lineW': 150}}}}, {'id': 'b', 'name': '乙'}]
    cfg = dict(items=[{'kind': 'choice', 'options': [{'item': {'frameId': 'a', 'font': 'SimSun',
               'frameOverride': {'big': {'bg': '#123456'}}}}]}],
               lib=[{'id': 'module1', 'name': '模块甲'}], frames=frames, defaultFrameId='a')
    status, result = call(server, 'bubble.json', cfg)
    assert status == 200
    saved = result['config']
    assert saved['frames'][0]['slots']['big']['paint']['lineW'] == 120
    assert saved['items'] == cfg['items']
    cfg['frames'].reverse()
    cfg['frames'][0]['name'] = '重命名'
    cfg['defaultFrameId'] = 'b'
    assert call(server, 'bubble.json', cfg)[1]['config']['frames'][0]['name'] == '重命名'
    bad = dict(cfg, frames=[{'id': 'bad', 'slots': {'big': {'svgCode': '<image href="local.svg"/>'}}}])
    assert call(server, 'bubble.json', bad)[0] == 400
    assert call(server, 'bubble.json')[1]['config']['defaultFrameId'] == 'b'
    cfg['frames'] = []
    assert call(server, 'bubble.json', cfg)[1]['config']['defaultFrameId'] == 'frame_classic'


def test_portable_sound_fallback_and_csp(tmp_path):
    assets = tmp_path / 'bundle' / 'webui'
    audio = assets / 'assets' / 'pet'
    audio.mkdir(parents=True)
    (audio / 'Ya1.wav').write_bytes(wav())
    server = WebUiServer(lambda: {},lambda: {},lambda *_:{},lambda *_:{},lambda *_:'',
                         pet_root=tmp_path / 'user', asset_dir=assets)
    server.start()
    try:
        with urlopen(server.url+'api/pet/sound/press.mp3?set=duck') as response:
            assert response.read() == wav()
            assert response.headers.get_content_type() == 'audio/wav'
            policy = response.headers['Content-Security-Policy']
            assert "script-src 'self'" in policy and "style-src 'self'" in policy
            assert "media-src 'self' data: blob:" in policy and "font-src 'self' data: blob:" in policy
        assert call(server, 'bubble-imgs.json')[1]['images'] == []
        assert call(server, 'role-image.png?id=../../private')[0] == 404
    finally:
        server.stop()
