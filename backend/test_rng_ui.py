"""Both RNG roles retain complete data independently of frontend visibility."""
from types import MethodType, SimpleNamespace

from backend import desktop_app
from backend.app.battle_session_cache import BattleSessionCache
from backend.app.field_policy import PolicyStore, project_payload
from backend.app.services.websocket_api import WebSocketApi


def role_snapshot(role, cursor, total, value, raw):
    return {'role': role, 'cursor': cursor, 'total': total, 'rate': 2.5,
            'label': role, 'status': '监控中',
            'predictions': [{'n': 1, 'frac': value, 'raw': raw}],
            'history': [{'seq': total, 'frac': value, 'raw': raw}]}


class Service:
    def __init__(self, roles):
        self.roles = roles
        self.args = None

    def set_capture_policy(self, policy):
        self.policy = policy

    def snapshot(self, history, predictions):
        self.args = history, predictions
        return {'status': '监控中', 'by_role': self.roles, 'selected': self.roles.get('imp')}


def holder(service):
    owner = SimpleNamespace(_rng_svc=service, _rng_source_epoch=1, _source_epoch=1,
        _rng_predict_count=7, _field_policy=PolicyStore(),
        _provider=SimpleNamespace(peek_frame_count=lambda: 44),
        _battle_cache=BattleSessionCache(),
        _websocket_api=WebSocketApi(False, 'test'))
    owner._cache_rng_from_service = MethodType(desktop_app.BackendRuntime._cache_rng_from_service, owner)
    return owner


def test_tick_publishes_battle_and_visual_sequences_together():
    roles = {'imp': role_snapshot('imp', 4, 12, .125, 0x1234),
             'trivial': role_snapshot('trivial', 9, 31, .875, 0xabcd)}
    owner = holder(Service(roles))
    desktop_app.BackendRuntime._on_rng_tick(owner)
    assert owner._rng_svc.args == (desktop_app.RNG_HISTORY_LEN, 7)
    for role, data in roles.items():
        assert owner._battle_cache.rng_role(role)['history'][0] == {'seq': data['total'], 'frac': data['history'][0]['frac']}
    assert set(owner._websocket_api.local_snapshot()['rng']['by_role']) == set(roles)


def test_missing_visual_sequence_clears_its_live_source():
    owner = holder(Service({'imp': role_snapshot('imp', 4, 12, .125, 1),
                            'trivial': role_snapshot('trivial', 9, 31, .875, 2)}))
    desktop_app.BackendRuntime._on_rng_tick(owner)
    del owner._rng_svc.roles['trivial']
    desktop_app.BackendRuntime._on_rng_tick(owner)
    assert 'trivial' not in owner._websocket_api.local_snapshot()['rng']['by_role']
    assert owner._battle_cache.rng_role('trivial')


def test_display_switches_keep_collection_and_export_complete():
    roles = {'imp': role_snapshot('imp', 4, 12, .125, 1),
             'trivial': role_snapshot('trivial', 9, 31, .875, 2)}
    owner = holder(Service(roles))
    policy = owner._field_policy.commit({key: {'display': False} for key in (
        'rng.predictions', 'rng.history', 'rng.cursor', 'rng.total', 'rng.rate')})
    desktop_app.BackendRuntime._on_rng_tick(owner)
    displayed = project_payload('rng', owner._rng_svc.snapshot(18, 7), policy, layer='display')
    for role, data in roles.items():
        assert displayed['by_role'][role].get('predictions') is None
        assert owner._battle_cache.rng_role(role)['predictions'][0] == {'n': 1, 'frac': data['predictions'][0]['frac']}


def test_export_payload_is_single_role_and_omits_raw_values():
    import json
    data = role_snapshot('imp', 4, 12, .125, 0x1234)
    data['history'][0]['ts'] = 123.5
    payload = desktop_app._build_rng_export_payload('imp', data, 'fixed-time')
    assert payload['role'] == 'imp'
    assert payload['history'] == [{'seq': 12, 'value': .125, 'timestamp': 123.5}]
    assert payload['predictions'] == [{'n': 1, 'value': .125}]
    assert 'raw' not in json.dumps(payload)


def test_each_role_can_export_its_full_history():
    owner = holder(Service({'imp': role_snapshot('imp', 4, 12, .125, 1),
                            'trivial': role_snapshot('trivial', 9, 31, .875, 2)}))
    for role, value in [('imp', .125), ('trivial', .875)]:
        payload = desktop_app.BackendRuntime.build_rng_export(owner, role)
        assert payload['role'] == role
        assert payload['history'][0]['value'] == value
        assert owner._rng_svc.args == (desktop_app.RNG_EXPORT_HISTORY_LEN, 7)


def test_final_rng_cache_exports_after_service_is_gone():
    owner = holder(None)
    owner._battle_cache.observe_rng({'imp': role_snapshot('imp', 4, 12, .125, 1)})
    assert desktop_app.BackendRuntime.build_rng_export(owner, 'imp')['history'][0]['value'] == .125


def test_old_rng_source_is_not_read_for_export():
    owner = holder(Service({'imp': role_snapshot('imp', 4, 12, .5, 1)}))
    owner._rng_source_epoch = 0
    owner._battle_cache.observe_rng({'imp': role_snapshot('imp', 4, 12, .125, 1)})
    assert desktop_app.BackendRuntime.build_rng_export(owner, 'imp')['history'][0]['value'] == .125
    assert owner._rng_svc.args is None
