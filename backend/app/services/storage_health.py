"""Read-only resource accounting for the existing settings workbench."""
from __future__ import annotations

import shutil

from ..resource_control.budget import directory_bytes
from ..storage.registry_generated import STORES
from ..storage_paths import data_root, store_path


def storage_status(resources, report_store=None) -> dict:
    root = data_root()
    state = resources.storage_status()
    categories = []
    for ident, descriptor in STORES.items():
        if ident == 'resource_versions':
            size, reclaimable = state['used'], state['reclaimable']
        else:
            size, reclaimable = directory_bytes(store_path(ident)), 0
        categories.append({'id': ident, 'bytes': size, 'reclaimableBytes': reclaimable,
                           'protectedBytes': max(0, size - reclaimable)})
    versions = []
    for version in state['versions']:
        reasons = version['references']
        protected = [item for item in reasons if item not in {'user', 'legacy'}]
        versions.append({'id': version['id'], 'removable': not protected,
                         'reason': '、'.join(protected) if protected else '手动安装／保留版本'})
    writer = getattr(report_store, '_writer', None) if report_store is not None else None
    health = {'healthy': None, 'message': '未核验历史归档完整性'}
    failures = 0
    if writer is not None:
        metrics = writer.metrics()
        failures = metrics['failedSessions']
        health = {'healthy': False if failures else None,
                  'message': '归档写入受阻，请查看日志' if failures else
                  '当前无待重试归档；历史完整性以各战报记录为准', 'metrics': metrics}
    target = root
    while not target.exists():
        target = target.parent
    return {'schema': 1, 'freeBytes': shutil.disk_usage(target).free,
            'reservedBytes': state['reserved'], 'categories': categories,
            'pendingFailures': failures, 'archive': health, 'versions': versions,
            'resourceCache': state['cache']}
