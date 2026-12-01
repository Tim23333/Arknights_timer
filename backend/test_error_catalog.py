"""Error catalog contract: codes are stable, complete and usable by the UI.

These tests are the guard rail that keeps the catalog honest as it grows: a new
code without a label, a state or a runbook anchor fails here before review.
"""
import pytest

from backend.app.errors import (
    BY_CODE, SPECS, CaptureError, DeviceError, TimelineError, code_for_reason,
    spec_for,
)
from backend.app.errors.catalog import LEGACY_REASONS


def test_catalog_codes_are_unique_and_grouped_by_domain():
    codes = [spec.code for spec in SPECS]
    assert len(codes) == len(set(codes)), 'duplicate error code'
    for spec in SPECS:
        assert spec.code.split('.')[0].isupper(), spec.code
        assert spec.label.strip(), spec.code
        assert spec.docs, f'{spec.code} has no runbook anchor'


def test_public_codes_are_actionable():
    for spec in SPECS:
        if not spec.public:
            continue
        assert spec.action, f'{spec.code} is public but has no action key'
        assert spec.hint, f'{spec.code} is public but has no user hint'


def test_every_legacy_reason_maps_to_a_registered_code():
    for reason, code in LEGACY_REASONS.items():
        assert reason == reason.lower(), reason
        assert code in BY_CODE, f'{reason} -> unknown code {code}'
        assert code_for_reason(reason) == code
        assert spec_for(code).state in ('waiting', 'unavailable', 'not_collected', 'historical', 'ok')


def test_unknown_reason_has_no_code():
    assert code_for_reason(None) is None
    assert code_for_reason('') is None
    assert code_for_reason('something_new') is None


def test_unregistered_code_fails_fast():
    with pytest.raises(KeyError):
        TimelineError('ADB.NOT_A_REAL_CODE')


def test_domain_subclass_rejects_foreign_code():
    with pytest.raises(ValueError):
        DeviceError('CAPTURE.READ_FAILED')
    error = DeviceError('ADB.ROOT_MISSING', 'adbd 以 UID 2000 运行', uid=2000)
    assert error.code == 'ADB.ROOT_MISSING'
    assert error.state == 'unavailable'
    assert error.retryable is True
    assert error.context == {'uid': 2000}
    assert '[ADB.ROOT_MISSING]' in str(error)


def test_context_is_bounded_and_drops_empty_values():
    error = CaptureError('CAPTURE.READ_FAILED', port='127.0.0.1:16416',
                         nothing=None, big='x' * 500)
    assert 'nothing' not in error.context
    assert len(error.context['big']) == 200


def test_runbook_lists_every_public_code():
    """docs/webui/ERRORS.md is the operator runbook; it must stay complete."""
    from pathlib import Path
    doc = (Path(__file__).resolve().parents[1] / 'docs' / 'webui' / 'ERRORS.md')
    text = doc.read_text(encoding='utf-8')
    missing = [spec.code for spec in SPECS if spec.public and spec.code not in text]
    assert not missing, f'codes missing from ERRORS.md: {missing}'
