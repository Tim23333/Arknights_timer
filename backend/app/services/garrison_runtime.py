"""Fingerprint loaded Python bytecode, rather than on-disk mtimes."""
from functools import lru_cache
from hashlib import sha256
import json
import marshal
from types import FunctionType

from ..contracts import garrison_evidence_contract


@lru_cache(maxsize=1)
def reliability_build():
    from core.pc.pc_garrison import PcGarrisonReader
    from .garrison_archive_writer import ArchiveWriter
    from .garrison_host_capture import HostCapture
    from .garrison_host_session import HostSession
    from .garrison_pc_protocol import PcProtocolLane
    from .garrison_pc_session import PcMemorySession
    from .garrison_source_resolver import SourceResolver
    from .garrison_report import BattleReportHistory
    from .garrison_evidence import EvidenceJournal
    from ..storage.garrison_archive import GarrisonArchive

    classes = (ArchiveWriter, HostCapture, HostSession, PcProtocolLane, PcMemorySession,
               SourceResolver, GarrisonArchive, PcGarrisonReader, BattleReportHistory, EvidenceJournal)
    functions = []
    for cls in classes:
        for value in vars(cls).values():
            value = value.__func__ if isinstance(value, (classmethod, staticmethod)) else value
            if isinstance(value, FunctionType):
                functions.append(value)
    hashes = {f'{fn.__module__}.{fn.__qualname__}': sha256(marshal.dumps(fn.__code__)).hexdigest() for fn in functions}
    hashes['contract'] = sha256(json.dumps(garrison_evidence_contract(), sort_keys=True).encode('utf-8')).hexdigest()
    return {'version': '2026-12-08.2', 'contractVersion': 1,
            'fingerprint': sha256(json.dumps(hashes, sort_keys=True).encode('ascii')).hexdigest()}
