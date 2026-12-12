"""One conservative work-set allowance shared by capture and its archive writer."""
from threading import RLock


class ArchiveWorkBudget:
    def __init__(self, limit=16 * 1024 * 1024, session_limit=4):
        self.limit = limit
        self.session_limit = session_limit
        self._owners = {}
        self._lock = RLock()

    @staticmethod
    def _usage(owners):
        versions = {key: value for _amount, items, _sessions in owners.values() for key, value in items.items()}
        return sum(amount for amount, _items, _sessions in owners.values()) + sum(item.memory_bytes for item in versions.values())

    def replace(self, owner, amount, versions=(), sessions=()):
        """Reserve before retaining a new version; immutable overlaps are charged too."""
        with self._lock:
            owners = {**self._owners, owner: (amount, {id(item): item for item in versions}, set(sessions))}
            owned_sessions = {session for _amount, _versions, group in owners.values() for session in group}
            if amount < 0 or self._usage(owners) > self.limit or len(owned_sessions) > self.session_limit:
                return False
            if amount or owners[owner][1] or owners[owner][2]:
                self._owners[owner] = owners[owner]
            else:
                self._owners.pop(owner, None)
            return True

    def used(self):
        with self._lock:
            return self._usage(self._owners)
