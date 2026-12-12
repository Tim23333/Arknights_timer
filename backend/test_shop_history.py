from backend.app.services.garrison_shop_history import ShopHistory


def sample(seq, free, round_number=3, seat=1):
    return {'phase': 3, 'round': round_number, 'selfSeat': seat, 'observedSeatCode': seat,
            'shop': {'refreshSeq': seq, 'goodsType': 0, 'specialRefresh': False,
                     'freeRefreshRemaining': free, 'level': 3, 'refreshPrice': 1, 'coin': 12-seq,
                     'items': [{'slotId': 0, 'chessId': 'example', 'price': 3}]}}


def test_gap_rollback_and_short_read():
    h = ShopHistory()
    for seq, free in [(7, 2), (8, 1), (8, 1), (11, 0), (8, 1), (11, 0)]:
        h.observe('a', sample(seq, free))
    assert [(x['seq'], x['kind']) for x in h.rows] == [(7,'baseline'), (8,'free'), (11,'unknown')]
    assert h.rows[-1]['missing'] == [9,10]
    h.observe('a', {**sample(11, 0), 'shop': None})
    h.observe('a', sample(12, 0))
    assert h.rows[-1]['kind'] == 'unknown'


def test_refresh_counter_does_not_recount_rolled_back_sequences_or_rounds(caplog):
    from backend.app.services.garrison_shop import RefreshCounts
    counts = RefreshCounts()
    for round_number, seq, free in [(3, 7, 2), (3, 8, 1), (3, 7, 2), (3, 7, 2), (3, 8, 1),
                                    (4, 1, 1), (4, 2, 1), (3, 7, 2), (4, 2, 1), (4, 3, 0)]:
        value = sample(seq, free, round_number)
        counts.observe('match', value)
    assert (value['shop']['paidRefreshTotal'], value['shop']['freeRefreshUsedTotal']) == (1, 2)
    assert (value['shop']['paidRefreshCount'], value['shop']['freeRefreshUsedCount']) == (1, 1)
    assert sum(getattr(record, 'evt', '') == 'garrison.shop.sequence_regressed'
               for record in caplog.records) == 1


def test_round_session_and_observer_boundaries():
    h = ShopHistory()
    h.observe('a', sample(8, 1))
    h.observe('a', sample(1, 2, round_number=4))
    h.observe('a', {**sample(2, 1, round_number=4), 'selfSeat': None})
    assert len(h.rows) == 2
    h.observe('b', sample(2, 2))
    assert len(h.rows) == 1 and h.rows[0]['kind'] == 'baseline'



def test_same_sequence_balance_change_and_observation_provenance():
    h = ShopHistory()
    h.observe('a', sample(1, 0))
    before = sample(1, 2)
    h.observe('a', before)
    latest = sample(2, 1)
    latest['chessState'] = {'hand': [{'chessId': 'x'}], 'sourceFrame': 8}
    latest['shop']['items'][0]['chessId'] = 'y'
    h.observe('a', latest)
    latest['chessState']['hand'].clear()
    row = h.rows[-1]
    assert row['freeBefore'] == 2 and row['kind'] == 'free'
    assert row['hand'] == {'sourceFrame': 8, 'items': [{'chessId': 'x'}]}
    assert row['sourceFrame'] is None and 'lineup' not in row


def test_history_checkpoint_and_seed_confirmed_late(tmp_path):
    from backend.app.services.garrison_report_store import GarrisonReportStore

    session = 'a' * 32
    store = GarrisonReportStore(tmp_path)
    store.shop_history.observe(session, sample(1, 2))
    store.shop_history.observe(session, sample(2, 1))
    report = {'captureSessionId': session, 'rounds': {'3': {}}, 'players': {'1': '甲'},
              'capture': {'stageId': 'stage', 'stageSeed': 2}}
    store.save(store.with_shop_history(report), finished=False, revision=1)
    other = GarrisonReportStore(tmp_path)
    archived = other.read(session)
    expected = archived['shopHistory']['rows']
    page = other.shop_page(session, 1, 1, 3)
    assert page == {'schema': 1, 'total': 2, 'rows': expected[1:], 'token': archived['shopHistoryRef']['token']}
    next_session = 'b' * 32
    other.shop_history.resume(next_session, archived, 'stage', None)
    other.shop_history.observe(next_session, sample(3, 1))
    assert len(other.shop_history.rows) == 1
    other.shop_history.resume(next_session, archived, 'stage', 2)
    assert [r['seq'] for r in other.shop_history.rows] == [1,2,3]
    other.shop_history.resume('c' * 32, archived, 'other', 2)
    assert other.shop_history.rows == ()


def test_hand_equipment_round_trips_with_its_piece_and_original_observation(tmp_path):
    from backend.app.services.garrison_report_store import GarrisonReportStore

    session = '1' * 32
    store = GarrisonReportStore(tmp_path)
    cards = [{'id': 7, 'chessId': 'same', 'equipment': ['item_a']},
             {'id': 9, 'chessId': 'same', 'equipment': []}, {'id': 3, 'chessId': 'old'}]
    store.shop_history.observe(session, {**sample(1, 2), 'chessState': {'hand': cards, 'sourceFrame': 17}})
    cards[0]['equipment'][:] = ['item_b']
    store.shop_history.observe(session, {**sample(2, 1), 'chessState': {'hand': cards[::-1], 'sourceFrame': 33}})
    report = {'captureSessionId': session, 'rounds': {'3': {}}, 'players': {'1': '甲'},
              'capture': {'stageId': 'stage', 'stageSeed': 2}}
    store.save(store.with_shop_history(report), finished=True, revision=2)
    archived = GarrisonReportStore(tmp_path).read(session)['shopHistory']['rows']
    assert [row['hand']['sourceFrame'] for row in archived] == [17, 33]
    assert [[(card['id'], card.get('equipment')) for card in row['hand']['items']] for row in archived] == [
        [(7, ['item_a']), (9, []), (3, None)], [(3, None), (9, []), (7, ['item_b'])],
    ]


def test_paged_api_and_bad_bounds(tmp_path):
    from urllib.error import HTTPError
    from urllib.request import urlopen
    import json

    import pytest
    from backend.app.services.garrison_report_store import GarrisonReportStore
    from backend.app.services.webui_server import WebUiServer

    store = GarrisonReportStore(tmp_path)
    session = 'c' * 32
    store.shop_history.observe(session, sample(8, 0))
    store.shop_history.observe(session, sample(9, 0))
    server = WebUiServer(lambda: {}, lambda: {}, lambda *_: {}, lambda *_: {}, lambda *_: '',
                         report_store=store)
    try:
        url = server.start().rstrip('/') + '/api/garrison/shop-history/' + session
        with urlopen(url + '?round=3&offset=1&limit=1', timeout=3) as response:
            page = json.load(response)
        assert page['total'] == 2 and page['rows'][0]['kind'] == 'paid'
        with pytest.raises(HTTPError) as bad:
            urlopen(url + '?offset=-1', timeout=3)
        assert bad.value.code == 400
    finally:
        server.stop()


def test_large_shop_history_pages_and_revision_switch(tmp_path, monkeypatch):
    import json
    from contextlib import contextmanager
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    import pytest
    from backend.app.services.garrison_report_store import GarrisonReportStore, _MAX_BYTES

    session = 'd' * 32
    store = GarrisonReportStore(tmp_path)
    h = ShopHistory()
    h.observe(session, sample(1, 0))
    item = {'slotId': 0, 'chessId': 'x' * 70000, 'price': 3}
    rows = [{**h.rows[0], 'seq': i, 'round': 1 + i // 90, 'items': [item]} for i in range(139)]
    report = {'captureSessionId': session, 'players': {}, 'rounds': {'1': {}},
              'shopHistory': {'schema': 1, 'rows': rows}}
    assert len(json.dumps(report)) > _MAX_BYTES
    store.save(report, finished=False, revision=1)
    metadata = store.read(session, include_shop=False)
    token = metadata['shopHistoryRef']['token']
    assert len(json.dumps(metadata)) < 4096
    assert store.read(session)['shopHistory']['rows'] == rows
    started, release = Event(), Event()
    transaction = store.archive.transaction

    @contextmanager
    def paused(*, write=False):
        with transaction(write=write) as db:
            if not write and not started.is_set():
                started.set()
                assert release.wait(3)
            yield db

    assert store.recent() and not started.is_set()
    with monkeypatch.context() as guard:
        guard.setattr(store.archive, 'transaction', paused)
        with ThreadPoolExecutor(max_workers=2) as pool:
            reading = pool.submit(store.shop_page, session, 37, 3, 2, token)
            assert started.wait(3)
            new_rows = [*rows, {**rows[-1], 'seq': 139}]
            saving = pool.submit(store.save, {**report, 'shopHistory': {'schema': 1, 'rows': new_rows}},
                                 finished=True, revision=2)
            release.set()
            assert reading.result()['rows'] == rows[127:130]
            saving.result()
    with pytest.raises(ValueError, match='版本'):
        store.shop_page(session, 0, 2, None, token)
    latest = store.read(session)
    assert latest['archive']['finished'] and latest['shopHistory']['rows'] == new_rows
    assert not list(tmp_path.glob('*.shop'))
    with store.archive.transaction(write=True) as db:
        db.execute("UPDATE shop_rows SET payload='broken' WHERE session=? AND ordinal=0", (session,))
    assert store.read(session)['shopHistoryStatus'] == 'unavailable'
    assert store.read(session)['archive']['finished']


def test_invalid_optional_history_does_not_break_base_or_capture(tmp_path):
    from backend.app.services.garrison_report_store import GarrisonReportStore
    session = 'e' * 32
    store = GarrisonReportStore(tmp_path)
    report = {'captureSessionId': session, 'players': {}, 'rounds': {'1': {}},
              'capture': {'stageId': 's', 'stageSeed': 1}}
    for rev, extension in enumerate(({'schema': 2, 'rows': []}, {'schema': 1, 'rows': [{'seq': 1}]}, 'bad')):
        broken = {**report, 'shopHistory': extension}
        store.save(broken, finished=False, revision=rev)
        assert store.read(session)['shopHistoryStatus'] == 'unavailable'
        h = ShopHistory()
        h.resume(session, broken, 's', 1)
        h.observe(session, sample(2, 0))
        assert h.rows[0]['kind'] == 'baseline'


def test_failed_segment_publication_keeps_old_report_and_removes_staged_file(tmp_path, monkeypatch):
    import pytest
    from backend.app.errors import StorageError
    from backend.app.services import garrison_report_store as storage

    store = storage.GarrisonReportStore(tmp_path)
    session = '7' * 32
    store.shop_history.observe(session, sample(1, 0))
    row = store.shop_history.rows[0]
    rows = [{**row, 'seq': i} for i in range(130)]
    report = {'captureSessionId': session, 'players': {}, 'rounds': {'3': {}},
              'shopHistory': {'schema': 1, 'rows': rows}}
    store.save(report, finished=False, revision=1)
    old_paths = set(tmp_path.iterdir())

    def reject(_db):
        raise OSError('disk busy')

    with monkeypatch.context() as guard:
        guard.setattr(store.archive, '_before_commit', reject)
        with pytest.raises(StorageError):
            store.save(report, finished=True, revision=2)
    assert set(tmp_path.iterdir()) == old_paths
    previous = store.read(session)
    assert previous['archive']['revision'] == 1
    assert previous['shopHistory']['rows'] == rows
    # Include the reference itself in the manifest's size limit.
    with monkeypatch.context() as guard:
        reference_bytes = len(__import__('json').dumps(store.archive.report(session), ensure_ascii=False, separators=(',', ':')).encode('utf-8'))
        guard.setattr(__import__('backend.app.storage.garrison_archive', fromlist=['REPORT_LIMIT']), 'REPORT_LIMIT', reference_bytes + 5)
        with pytest.raises(StorageError):
            store.save({**report, 'title': '1234567890'}, finished=True, revision=2)
    assert set(tmp_path.iterdir()) == old_paths
    assert store.read(session)['archive']['revision'] == 1


def test_segment_page_detects_missing_indexed_rows(tmp_path):
    import json
    from zipfile import ZipFile
    import pytest
    from backend.app.services import garrison_shop_archive as segments

    session = 'a' * 32
    token = 'b' * 32
    with ZipFile(tmp_path / f'{session}.{token}.shop', 'w') as archive:
        archive.writestr('index.json', json.dumps([{'3': 2}]))
        archive.writestr('0.jsonl', '{"round":3}\n')
    with pytest.raises(ValueError, match='索引'):
        segments.page(tmp_path, session, {'schema': 1, 'token': token, 'count': 2}, 0, 2, 3)


def test_concurrent_save_cannot_overwrite_newer_revision(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from backend.app.services.garrison_report_store import GarrisonReportStore

    store = GarrisonReportStore(tmp_path)
    report = {'captureSessionId': '8' * 32, 'players': {}, 'rounds': {}}
    paused_old, entered_new, started_new, release = Event(), Event(), Event(), Event()

    def paused(db):
        if db.execute('SELECT revision FROM reports').fetchone()[0] == 1:
            paused_old.set()
            assert release.wait(3)
        else:
            entered_new.set()

    def finish():
        started_new.set()
        store.save(report, finished=True, revision=2)

    monkeypatch.setattr(store.archive, '_before_commit', paused)
    with ThreadPoolExecutor(max_workers=2) as pool:
        old = pool.submit(store.save, report, finished=False, revision=1)
        assert paused_old.wait(2)
        final = pool.submit(finish)
        try:
            assert started_new.wait(2)
            assert not entered_new.wait(0.1)
        finally:
            release.set()
        old.result()
        final.result()
    assert store.read(report['captureSessionId'])['archive']['finished']
