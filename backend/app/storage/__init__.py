"""Application-owned stores for recoverable desktop workspaces."""

from collections.abc import Callable
from pathlib import Path

from . import deployment_drafts, roguelike_conditions, timeline_workspace
from .workspace_database import WorkspaceConflict, WorkspaceDatabase, document

__all__ = ['WorkspaceConflict', 'WorkspaceStorage']


class WorkspaceStorage:
    def __init__(self, path: Path | None = None) -> None:
        self._database = WorkspaceDatabase(path)
        self.path = self._database.path

    def handle(self, kind: str, request: dict, *, run_scope: dict | None = None,
               revalidate_run: Callable[[], dict] | None = None,
               retain_resource: Callable[[str], None] | None = None) -> dict:
        value = document(request)
        operation, data, revision = value.get('op'), value.get('data'), value.get('revision')
        if not isinstance(operation, str) or (revision is not None and (type(revision) is not int or revision < 0)):
            raise ValueError('工作区请求格式无效')
        if kind == 'roguelike':
            return roguelike_conditions.handle(self._database, operation, data, revision, run_scope, revalidate_run)
        if kind == 'deployment':
            return deployment_drafts.handle(self._database, operation, data, revision, retain_resource)
        if kind == 'timeline':
            return timeline_workspace.handle(self._database, operation, data, revision)
        raise ValueError('未知工作区类型')
