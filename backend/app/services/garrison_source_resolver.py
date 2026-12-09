"""Select independently verified candidates. Comparison never invalidates selection."""
from __future__ import annotations

import logging
from collections import OrderedDict
from hashlib import sha256
import json

from ..contracts import garrison_evidence_contract


_LOG = logging.getLogger(__name__)
_CONTRACT = garrison_evidence_contract()
_PRIORITY = tuple(_CONTRACT['x-policy']['priority'])
_MISSING = object()


def fingerprint(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                             separators=(',', ':')).encode('utf-8')).hexdigest()


class SourceResolver:
    """One match owner; bounded discrepancy aggregation, no mutable candidate ownership."""

    def __init__(self, *, match='', journal=None, diagnostic=None):
        self.match = match
        self.journal = journal
        self.diagnostic = diagnostic
        self._differences = OrderedDict()
        self.observed_at = ''
        self.source_frame = None
        self._origins = OrderedDict()
        pending_budget = getattr(journal, 'budget', None)
        self._index_budget = getattr(pending_budget, 'parent', pending_budget)

    def _charge_index(self):
        return self._index_budget is None or self._index_budget.replace(
            ('source-index', id(self)), len(self._origins) * 768 + len(self._differences) * 512)

    def close(self):
        self._origins.clear()
        self._differences.clear()
        if self._index_budget:
            self._index_budget.replace(('source-index', id(self)), 0)

    def restore_origins(self, report):
        for number, row in report.get('rounds', {}).items():
            for metric, state in row.get('sourceStates', {}).items():
                if state.get('source') != 'memory' or '.' not in metric:
                    continue
                field, seat = metric.split('.', 1)
                values = row.get(field, {})
                value = values.get(seat, values.get(int(seat))) if seat.isdigit() else None
                if value is not None:
                    self._origins[int(number), metric] = (fingerprint(value), state.get('sourceFrame'), state.get('observedAt', ''), True)
        if not self._charge_index():
            self._origins.clear()
            self._charge_index()

    def select(self, metric, memory=_MISSING, protocol=_MISSING, *, number=1,
               observed_at='', source_frame=None, comparable=True):
        candidates = {'memory': memory, 'protocol': protocol}
        observed_at = observed_at or self.observed_at
        source_frame = self.source_frame if source_frame is None else source_frame
        present = {key: value for key, value in candidates.items() if value is not _MISSING and value is not None}
        selected = next((source for source in _PRIORITY if source in present), None)
        origin = None
        if 'memory' in present:
            key = number, metric
            digest = fingerprint(present['memory'])
            origin = self._origins.get(key)
            if origin is None or origin[0] != digest:
                origin = digest, source_frame, observed_at, False
                self._origins[key] = origin
                if len(self._origins) > 4096:
                    self._origins.popitem(last=False)
                if not self._charge_index():
                    self._origins.pop(key, None)
                    origin = digest, None, '', True
        comparison = ('matched' if present.get('memory', _MISSING) == present.get('protocol', _MISSING)
                      else 'different') if len(present) == 2 and comparable else (
                          'not_comparable' if len(present) == 2 else 'pending')
        if self.journal:
            for source, value in present.items():
                self.journal.record(number, metric, source, value, origin[2] if source == 'memory' else observed_at,
                                    origin[1] if source == 'memory' else None)
        key = number, metric
        if comparison == 'different':
            digest = fingerprint(present)
            prior = self._differences.get(key)
            count = prior[1] + 1 if prior and prior[0] == digest else 1
            if prior is None or prior[0] != digest:
                detail = {
                    'evt': 'garrison.source.discrepancy', 'match': self.match, 'round': number,
                    'metric': metric, 'memory_value': present['memory'], 'protocol_value': present['protocol'],
                    'selected_source': selected, 'source_frame': source_frame, 'observed_at': observed_at,
                    'contract_version': 1, 'previous_occurrences': prior[1] if prior else 0}
                if self.diagnostic:
                    try:
                        self.diagnostic('error', detail['evt'], '卫戍双来源数据不一致，采用合格内存值',
                                        **{k: v for k, v in detail.items() if k != 'evt'})
                    except Exception:
                        _LOG.error('卫戍双来源数据不一致，采用合格内存值；诊断写入失败', extra=detail, exc_info=True)
                else:
                    _LOG.error('卫戍双来源数据不一致，采用合格内存值', extra=detail)
            self._differences[key] = digest, count
            self._differences.move_to_end(key)
            while len(self._differences) > 1024:
                self._differences.popitem(last=False)
            while self._differences and not self._charge_index():
                old_key, old = self._differences.popitem(last=False)
                _LOG.info('卫戍来源差异聚合释放 round=%s metric=%s occurrences=%s',
                          old_key[0], old_key[1], old[1], extra={'evt': 'garrison.source.summary'})
        elif key in self._differences and comparison == 'matched':
            prior = self._differences.pop(key)
            _LOG.info('卫戍双来源差异已恢复', extra={'evt': 'garrison.source.recovered',
                      'match': self.match, 'round': number, 'metric': metric, 'occurrences': prior[1]})
        state = {'collectionState': 'last_known' if selected == 'memory' and origin[3] else 'current' if selected else 'unavailable',
                 'source': selected, 'comparisonState': comparison, 'contractVersion': 1,
                 'sourceFrame': origin[1] if selected == 'memory' else None,
                 'observedAt': origin[2] if selected == 'memory' else observed_at}
        if comparison == 'different':
            state['discrepancyCount'] = count
        return (present[selected] if selected else None), state

    def seats(self, metric, memory, protocol, *, number=1, states=None, **context):
        memory, protocol = memory or {}, protocol or {}
        # JSON archives stringify seats; never let 1 and "1" become two
        # independently serialized cells for the same seat.
        keys = memory.keys() or protocol.keys()
        seat_key = str if any(isinstance(key, str) for key in keys) else int
        memory = {seat_key(key): value for key, value in memory.items()}
        protocol = {seat_key(key): value for key, value in protocol.items()}
        result = {}
        for seat in sorted(memory.keys() | protocol.keys(), key=str):
            value, state = self.select(f'{metric}.{seat}', memory.get(seat, _MISSING), protocol.get(seat, _MISSING),
                                       number=number, **context)
            if state['source'] is not None:
                result[seat] = value
            if states is not None:
                states[f'{metric}.{seat}'] = state
        return result
