"""State-based controller doubles for worker and source-boundary regressions."""
from types import SimpleNamespace


class RuntimeStub(SimpleNamespace):
    def _set_status(self, domain, message):
        status = dict(getattr(self, 'status', {}))
        status[domain] = str(message)
        self.status = status

    def _set_progress(self, **updates):
        self.progress = {**getattr(self, 'progress', {}), **updates}
