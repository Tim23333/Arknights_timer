"""Single log format contract: field order, level policy, limiting, rotation.

A log line is a JSON object; the rendered text is only a projection. These tests
pin the reserved keys so context can never shadow them, and they prove that
repeating failures are deduplicated without hiding that they happened.
"""
import json
import logging

from backend.app.logging_setup import (
    JsonlSink, LEVEL_ORDER, MESSAGE_LIMIT, RateLimiter, TimelineLogger, build_record, render,
)

RESERVED = {'ts', 'lvl', 'sev', 'seq', 'evt', 'code', 'dom', 'scope', 'sid', 'th', 'msg', 'ctx', 'exc'}


def make_logger(tmp_path, **kwargs):
    sink = JsonlSink(tmp_path / 'session_test.jsonl')
    return TimelineLogger(sink, 'sid-1', **kwargs), sink


def read_lines(path):
    return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line.strip()]


def test_record_has_fixed_field_order_and_reserved_keys():
    record = build_record(level='warn', event='capture.unavailable', message='读取失败',
                          session_id='s', thread='t', sequence=3,
                          code='CAPTURE.READ_FAILED', domain='capture',
                          context={'ts': 'evil', 'port': 16416})
    assert list(record) == ['ts', 'lvl', 'sev', 'seq', 'evt', 'code', 'dom',
                            'scope', 'sid', 'th', 'msg', 'ctx', 'exc']
    assert set(record) == RESERVED
    assert record['ctx'] == {'port': 16416}, 'context must not shadow reserved keys'
    assert record['sev'] == 13
    assert record['ts'].endswith(('+08:00', '+00:00', '+0800', '+0000')) or len(record['ts']) == 29


def test_level_filter_drops_below_minimum_before_formatting(tmp_path):
    logger, sink = make_logger(tmp_path, minimum='warn')
    assert logger.debug('capture.tick', 'detail') is None
    record = logger.warn('capture.retry', '重试')
    assert record is not None
    rows = read_lines(sink.path)
    assert [row['lvl'] for row in rows] == ['warn']


def test_repeated_code_is_limited_and_reports_suppressed_count(tmp_path):
    limiter = RateLimiter(window=60.0, burst=1)
    logger, sink = make_logger(tmp_path, minimum='info', limiter=limiter)
    assert logger.warn('capture.unavailable', '缺 root', code='ADB.ROOT_MISSING')
    for _ in range(3):
        assert logger.warn('capture.unavailable', '缺 root', code='ADB.ROOT_MISSING') is None
    assert logger.suppressed == 3
    rows = read_lines(sink.path)
    assert len(rows) == 1


def test_rate_limiter_keeps_active_keys_under_high_cardinality():
    limiter = RateLimiter(window=20, max_keys=2)
    assert limiter.allow('first', 0) == (True, 0)
    assert limiter.allow('second', 1) == (True, 0)
    assert all(not limiter.allow(str(key), 2)[0] for key in range(100))
    assert limiter.allow('first', 3) == (False, 1)
    assert limiter.allow('first', 20) == (True, 1)
    assert limiter.allow('third', 21) == (True, 0)
    assert limiter.allow('first', 21) == (False, 1)


def test_feature_scopes_rate_limit_independently_and_follow_typed_errors(tmp_path):
    from backend.app.errors import CaptureError
    from backend.app.event_scope import event_scope

    logger, sink = make_logger(tmp_path, limiter=RateLimiter(window=60.0))
    with event_scope('overview'):
        assert logger.warn('capture.retry', code='CAPTURE.READ_FAILED')
        assert logger.warn('capture.retry', code='CAPTURE.READ_FAILED') is None
    with event_scope('roguelike'):
        assert logger.warn('capture.retry', code='CAPTURE.READ_FAILED')
        error = CaptureError('CAPTURE.READ_FAILED')
    logger.failure(error, 'webui.command.late')
    logger.warn('garrison.pc.scene', '等待状态')
    assert [row['scope'] for row in read_lines(sink.path)] == ['overview', 'roguelike', 'roguelike', 'garrison']


def test_error_records_keep_the_stack(tmp_path):
    logger, sink = make_logger(tmp_path)
    try:
        raise ValueError('boom')
    except ValueError as exc:
        logger.failure(exc, 'capture.round', code='CAPTURE.READ_FAILED')
    record = read_lines(sink.path)[-1]
    assert record['code'] == 'CAPTURE.READ_FAILED'
    assert record['exc']['type'] == 'ValueError'
    assert 'boom' in record['exc']['msg']
    assert 'Traceback' in record['exc']['stack']


def test_structured_diagnostics_redact_persisted_secrets_and_stack_paths(tmp_path):
    logger, sink = make_logger(tmp_path)
    source = r'D:\Build User\private\detail.py'
    scope = {}
    exec(compile('def failed():\n    raise ValueError("password=exception-secret")', source, 'exec'), scope)
    try:
        scope['failed']()
    except ValueError as error:
        logger.error('capture.read',
                     'authorization: Bearer abc123 url=https://queryuser:querypass@example.invalid/route?k=query-secret',
                     exc=error, token='context-token', nested={'client_secret': 'nested-secret'},
                     path=source, sourceFrame=123, health=1.23e-12)
    text = sink.path.read_text(encoding='utf-8')
    for value in ('exception-secret', 'abc123', 'queryuser', 'querypass', 'query-secret',
                  'context-token', 'nested-secret', 'Build User'):
        assert value not in text
    record = json.loads(text)
    assert record['ctx']['sourceFrame'] == 123
    assert record['ctx']['health'] == 1.23e-12
    assert record['ctx']['token'] == '[已隐藏]'
    assert 'example.invalid/route' in record['msg']
    assert 'detail.py", line 2, in failed' in record['exc']['stack']


def test_stdio_keeps_a_bounded_partial_line_and_recovers_after_newline(tmp_path):
    from backend.app.diagnostic_log import _DiagnosticTextStream

    logger, sink = make_logger(tmp_path)
    stream = _DiagnosticTextStream(logger, 'stderr')
    assert stream.write('x' * 100_000) == 100_000
    assert len(stream._buffer) <= MESSAGE_LIMIT + 1
    assert stream.write('\r\nnext line\npartial') == 19
    stream.flush()
    messages = [line['msg'] for line in read_lines(sink.path)]
    assert messages == ['x' * MESSAGE_LIMIT + '…', 'next line', 'partial']


def test_render_projects_fixed_columns_so_lines_align():
    common = dict(lvl='error', evt='capture.unavailable', message='内存读取失败',
                  session_id='s', thread='ak-garrison', sequence=1, domain='capture',
                  context={'port': '16416'})
    with_code = build_record(level='error', event='capture.unavailable',
                             message='内存读取失败', session_id='s', thread='ak-garrison',
                             sequence=1, code='CAPTURE.READ_FAILED', domain='capture',
                             context={'port': '16416'})
    without = build_record(level='info', event='app.log', message='启动',
                           session_id='s', thread='ak-garrison', sequence=2)
    first = render(with_code)
    second = render(without)
    assert 'ERROR' in first
    assert 'CAPTURE.READ_FAILED' in first
    assert 'ak-garrison' in first
    assert 'port=16416' in first
    # 消息必须从同一列开始，否则面板里看起来就是参差的。
    assert first.index('内存读取失败') == second.index('启动')
    assert first.index('ak-garrison') == second.index('ak-garrison')


def test_render_uses_dash_placeholder_for_missing_code():
    record = build_record(level='info', event='app.log', message='启动',
                          session_id='s', thread='MainThread', sequence=1)
    text = render(record)
    assert ' - ' in text, text
    assert '[' not in text, 'code must not be wrapped in brackets'


def test_render_keeps_context_and_stack_after_the_message():
    record = build_record(level='warn', event='capture.retry', message='重试',
                          session_id='s', thread='t', sequence=1,
                          code='CAPTURE.READ_FAILED', context={'attempt': 2})
    text = render(record)
    assert '重试 | attempt=2' in text


def test_rotation_keeps_bounded_backups(tmp_path):
    sink = JsonlSink(tmp_path / 'session_rot.jsonl', max_bytes=400, keep=2)
    logger = TimelineLogger(sink, 'sid')
    for index in range(40):
        logger.info('capture.round', f'line {index}')
    sink.close()
    names = sorted(path.name for path in tmp_path.glob('session_rot*'))
    assert 'session_rot.jsonl' in names
    assert len(names) <= 3, names
    assert all(path.stat().st_size >= 0 for path in tmp_path.glob('session_rot*'))


def test_stdlib_bridge_forwards_info_without_raising(tmp_path):
    from backend.app.logging_setup import install_stdlib_bridge, remove_stdlib_bridge
    logger, sink = make_logger(tmp_path)
    forwarded = []

    class Sink:
        def emit(self, level, event, message, **kwargs):
            forwarded.append((level, event, message))
            return logger.emit(level, event, message, **kwargs)

    existing = list(logging.getLogger().handlers)
    bridge = install_stdlib_bridge(Sink(), 'info')
    try:
        logging.getLogger('core.emulator.enemy_health.memcore').info('桥接生效 %s', 1)
    finally:
        remove_stdlib_bridge(bridge)
    assert logging.getLogger().handlers == existing
    rows = read_lines(sink.path)
    assert rows[-1]['msg'] == '桥接生效 1'
    assert rows[-1]['evt'] == 'log.core.emulator.enemy_health.memcore'
    assert rows[-1]['lvl'] == 'info'
    assert forwarded == [('info', 'log.core.emulator.enemy_health.memcore', '桥接生效 1')]


def test_levels_are_ordered_for_filtering():
    assert LEVEL_ORDER['trace'] < LEVEL_ORDER['debug'] < LEVEL_ORDER['info']


def test_stdlib_format_failure_is_counted_without_recursive_logging(tmp_path):
    from backend.app.diagnostic_log import DiagnosticLogManager
    manager = DiagnosticLogManager(tmp_path)
    try:
        source = logging.Logger('garrison.review')
        source.addHandler(manager._bridge)
        source.warning('invalid number %d', 'not-a-number')
        source.warning('next event')
        assert manager.summary()['bridgeFailures'] == 1
        assert manager.snapshot()['items'][-1]['record']['msg'] == 'next event'
    finally:
        manager.close()


def test_export_handles_malformed_json_records_between_valid_lines():
    from backend.app.diagnostic_log import DiagnosticLogManager
    text = DiagnosticLogManager._rendered_session_text([
        b'{"msg":"before"}\n[]\n{"ctx":[1]}\n{"exc":"invalid"}\n{"msg":"after"}\n'
    ])
    assert all(x in text for x in ('before', '[]', 'after'))


def test_nonfinite_metric_is_valid_json_for_javascript(tmp_path):
    logger, sink = make_logger(tmp_path)
    logger.warn('capture.metric', '采样', elapsed=float('inf'), rate=float('nan'))
    sink.close()
    def reject(value):
        raise ValueError(value)
    record = json.loads(sink.path.read_text(encoding='utf8'), parse_constant=reject)
    assert record['ctx']['elapsed'] is None and record['ctx']['rate'] is None


def test_sink_recovers_after_rotation_reopen_failure(tmp_path, monkeypatch):
    from pathlib import Path
    sink = JsonlSink(tmp_path / 'session_rot.jsonl', max_bytes=1)
    with monkeypatch.context() as patch:
        def denied(*args, **kwargs):
            raise PermissionError('temporarily locked')
        patch.setattr(Path, 'open', denied)
        sink.write({'seq': 1})
    sink.write({'seq': 2})
    sink.close()
    assert sink.written == 2 and sink.dropped == 0 and sink.io_failures == 1
    assert [json.loads(p.read_text(encoding='utf-8'))['seq']
            for p in sorted(tmp_path.glob('session_rot.*.jsonl'), reverse=True)] == [1, 2]
    assert LEVEL_ORDER['info'] < LEVEL_ORDER['warn'] < LEVEL_ORDER['error']


def test_log_directory_unavailable_at_startup_keeps_live_diagnostics(tmp_path):
    from backend.app.diagnostic_log import DiagnosticLogManager
    root = tmp_path / 'blocked'
    root.write_bytes(b'')
    manager = DiagnosticLogManager(root)
    try:
        assert manager.snapshot()['items'][0]['code'] == 'STORAGE.WRITE_FAILED'
        assert manager.summary()['dropped'] >= 1
        root.unlink()
        manager.log('storage recovered')
        assert read_lines(manager.log_path)[-1]['msg'] == 'storage recovered'
    finally:
        manager.close()


def test_session_export_survives_startup_disk_failure_and_preserves_sequence_after_recovery(tmp_path):
    from backend.app.diagnostic_log import DiagnosticLogManager
    from zipfile import ZipFile
    root = tmp_path / 'blocked'
    root.write_bytes(b'')
    manager = DiagnosticLogManager(root)
    try:
        manager.log('before recovery')
        target = manager.export_session(tmp_path / 'fallback.log')
        assert 'before recovery' in target.read_text(encoding='utf-8')
        root.unlink()
        manager.log('after recovery')
        with ZipFile(manager.build_package(tmp_path / 'recovered.zip', context={})) as bundle:
            rows = [json.loads(line) for line in bundle.read('session.jsonl').splitlines()]
            assert [row['seq'] for row in rows] == [1, 2, 3]
            assert [row['msg'] for row in rows[1:]] == ['before recovery', 'after recovery']
            assert rows[0]['code'] == 'STORAGE.WRITE_FAILED'
    finally:
        manager.close()


def test_lost_writer_handle_is_reopened_on_next_record(tmp_path):
    sink = JsonlSink(tmp_path / 'session.jsonl')
    sink._stream.close()
    try:
        sink.write({'seq': 1})
        sink.write({'seq': 2})
        assert sink.dropped == 1
        assert json.loads(sink.path.read_text(encoding='utf-8')) == {'seq': 2}
    finally:
        sink.close()


def test_failed_native_fault_handler_releases_file_and_leaves_existing_handler_alone(tmp_path, monkeypatch):
    import faulthandler
    from backend.app.diagnostic_log import DiagnosticLogManager
    files, disabled = [], []
    def fail(*, file, all_threads):
        files.append(file)
        raise RuntimeError('fixture registration failure')
    monkeypatch.setattr(faulthandler, 'enable', fail)
    monkeypatch.setattr(faulthandler, 'disable', lambda: disabled.append(True))
    manager = DiagnosticLogManager(tmp_path)
    try:
        assert not manager.enable_fault_handler()
        assert files[0].closed
    finally:
        manager.close()
    assert not disabled


def test_escalated_error_keeps_stack_even_after_warning_and_wall_clock_rollback(tmp_path, monkeypatch):
    now = [1_000.0]
    elapsed = [5.0]
    monkeypatch.setattr('backend.app.logging_setup.time.monotonic', lambda: elapsed[0])
    logger, sink = make_logger(tmp_path, clock=lambda: now[0])
    try:
        code = 'CAPTURE.READ_FAILED'
        logger.warn('capture.retry', 'retrying', code=code)
        now[0] -= 300
        logger.failure(ValueError('broken'), 'capture.retry', code=code)
        assert logger.warn('capture.retry', 'retrying', code=code) is None
        elapsed[0] += 21
        logger.warn('capture.retry', 'retrying', code=code)
        rows = read_lines(sink.path)
        assert [row['lvl'] for row in rows] == ['warn', 'error', 'warn']
        assert rows[1]['exc']['type'] == 'ValueError'
        assert rows[2]['ctx']['suppressed'] == 1
    finally:
        sink.close()
