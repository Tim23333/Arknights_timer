"""Engine failure classification: one table, tested, never guesses a code."""
import pytest

from backend.app.errors import BY_CODE
from backend.app.services.engine_errors import DEFAULT_CODE, RULES, classify_failure


def test_every_rule_targets_a_registered_code():
    for needles, code in RULES:
        assert needles, code
        assert code in BY_CODE, code
    assert DEFAULT_CODE in BY_CODE


@pytest.mark.parametrize('message,expected', [
    ('卫戍引擎需要模拟器的 ADB Root 已可用', 'ADB.ROOT_MISSING'),
    ('adbd 以 UID 2000 运行', 'ADB.ROOT_MISSING'),
    ('卫戍私有内存服务不支持该 Android 架构', 'ENGINE.ARCH_UNSUPPORTED'),
    ('缺少卫戍私有内存服务，请先构建设备端程序', 'ENGINE.BINARY_MISSING'),
    ('无法创建卫戍内存通道的 ADB 转发', 'ADB.FORWARD_FAILED'),
    ('设备端卫戍内存监听启动超时', 'ENGINE.IPC_FAILED'),
    ('卫戍内存通道的设备操作失败', 'ENGINE.IPC_FAILED'),
    ('tcpdump: not found', 'CAPTURE.READ_FAILED'),
    ('area grid set bounds', 'CAPTURE.SCENE_PENDING'),
    ('duplicated chess position', 'CAPTURE.SCENE_PENDING'),
    ('offset mismatch in generated_offsets', 'CAPTURE.SCENE_PENDING'),
    # 框架不核验游戏版本：任何版本/偏移字样都只算"载入中"。
    ('version mismatch', 'CAPTURE.SCENE_PENDING'),
    # 切场/进局瞬间的绑定失败是过渡态，绝不能报成"版本不匹配"。
    ('battle layout field count', 'CAPTURE.SCENE_PENDING'),
    ('garrison chess grid not initialized', 'CAPTURE.SCENE_PENDING'),
    ('clock unavailable', 'CAPTURE.SCENE_PENDING'),
    ('empty binding', 'CAPTURE.SCENE_PENDING'),
    ('battle controller replaced', 'CAPTURE.SCENE_PENDING'),
])
def test_known_messages_map_to_actionable_codes(message, expected):
    assert classify_failure(message) == expected


def test_transient_binding_failures_never_claim_a_version_mismatch():
    """回归：进局瞬间的 binding 错误曾被误报成「游戏版本不匹配」。"""
    for message in ('empty binding', 'controller pointer', 'battle object class changed',
                    'active garrison area is empty', 'class identity changed'):
        assert classify_failure(message) == 'CAPTURE.SCENE_PENDING', message


def test_unknown_and_empty_messages_fall_back_without_inventing_codes():
    assert classify_failure('something totally new') == DEFAULT_CODE
    assert classify_failure('') == DEFAULT_CODE
    assert classify_failure(None) == DEFAULT_CODE


def test_classification_is_case_insensitive():
    assert classify_failure('ADB ROOT missing') == 'ADB.ROOT_MISSING'
    assert classify_failure('Area Grid Set Bounds') == 'CAPTURE.SCENE_PENDING'
