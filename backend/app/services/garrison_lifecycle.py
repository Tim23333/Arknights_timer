"""User-visible milestones from current memory and verified protocol evidence.

The Qt owner feeds this observer the latest snapshots on changes and deadlines.
The observer never starts a worker or reads a device.
"""
from dataclasses import dataclass

from .error_notice import frame_jitter_only


@dataclass(frozen=True)
class Notice:
    title: str
    text: str
    level: str = 'info'
    semantic: str = 'info'


_TRANSIENT = {
    'CAPTURE.READ_FAILED', 'CAPTURE.FRAME_INCONSISTENT', 'CAPTURE.SCENE_PENDING',
    'CAPTURE.SOURCE_UNAVAILABLE', 'CAPTURE.NOT_IN_MATCH', 'ADB.EMULATOR_NOT_RUNNING',
}


class GarrisonLifecycle:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.session: str | None = None
        self.deadline: float | None = None
        self._pending = ''
        self._prepared = False
        self._waiting = ''
        self._settled = False
        self._linked = False
        self._protocol = False
        self._interrupted = False

    def _delay(self, stage: str, now: float, seconds: float) -> bool:
        if stage != self._pending:
            self._pending = stage
            self.deadline = now + seconds
        return now >= self.deadline

    def _cancel(self) -> None:
        self._pending = ''
        self.deadline = None

    def _waiting_notice(self, stage: str, notice: Notice) -> Notice | None:
        self._cancel()
        if self._waiting == stage:
            return None
        self._waiting = stage
        return notice

    @staticmethod
    def manual_selection(meta: dict) -> bool:
        return meta.get('manualSelectionRequired') is True or meta.get('code') == 'ADB.DEVICE_NOT_SELECTED'

    def owns_error(self, meta: dict) -> bool:
        """True when an actionable or debounced lifecycle message owns this code."""
        return (self.manual_selection(meta)
                or meta.get('code') == 'ADB.EMULATOR_NOT_RUNNING'
                or bool(self.session and meta.get('code') in _TRANSIENT))

    def observe(self, snapshot: dict, protocol: str, owner: str | None, *, now: float) -> Notice | None:
        meta = snapshot.get('meta') or {}
        status, reason, code = snapshot.get('status'), meta.get('reason'), meta.get('code')
        host = meta.get('source') == 'host_protocol'
        pc_memory = meta.get('source') == 'pc_scene'
        if status == 'disabled':
            self.reset()
            return None
        if not host and self.manual_selection(meta):
            self._interrupted = self._linked
            return self._waiting_notice('select', Notice('需要选择 ADB 设备', '点击「模拟器」选择 ADB 设备。', 'warn', 'warn'))
        if code and code not in _TRANSIENT and reason != 'scene_finished':
            # The existing actionable-error channel owns the immediate warning.
            self._cancel()
            self._waiting = ''
            self._interrupted = self._linked
            return None
        previous = snapshot.get('lastBattle') or {}
        host_finished = (host or pc_memory) and (snapshot.get('finished') is True
                                                 or (status == 'active' and snapshot.get('phase') == 8))
        awaiting = reason == 'scene_unbound' or ((host or pc_memory) and status == 'waiting')
        closed_current = self.session and previous.get('captureSessionId') == self.session and previous.get('finished') is True
        if reason == 'scene_finished' or host_finished or (awaiting and closed_current):
            self.reset()
            self._settled = True
            return None
        if protocol == 'worker_failed':
            self._cancel()
            self._protocol = False
            return None
        session = snapshot.get('captureSessionId')
        if status == 'active' and meta.get('collectionState') == 'current' and isinstance(session, str) and session:
            if (host or pc_memory) and (protocol != 'capturing' or owner != session):
                return self._loss(now)
            return self._active(session, snapshot.get('round'), protocol, owner, now, host=host, pc_memory=pc_memory)
        if pc_memory and reason == 'scene_transition' and session == self.session == owner and protocol == 'capturing':
            self._cancel()
            return None
        if pc_memory and frame_jitter_only(meta.get('sceneCode'), meta.get('sceneIssues')):
            self._cancel()
            return None
        if self.session:
            if status == 'old' and session and session != self.session:
                self._cancel()
                return None
            return self._loss(now)
        if host or pc_memory:
            self._cancel()
            if self._settled:
                return None
            target = 'PC 客户端' if meta.get('target') == 'pc' else '模拟器'
            if protocol == 'waiting_game':
                return self._waiting_notice(protocol, Notice(f'等待{target}启动', '启动后会自动连接。'))
            if protocol == 'waiting_match':
                text = '进入卫戍对局后会自动采集。' if pc_memory else '等待本机网卡上的对局连接。'
                return self._waiting_notice(protocol, Notice('卫戍引擎已就绪', text))
            return None
        if protocol == 'opening_armed' and (status == 'locating' or reason in ('scene_unbound', 'scene_pending')):
            self._prepared = True
            return self._waiting_notice('armed', Notice('卫戍引擎已就绪', '开局监听已开启，可以进局。'))
        if status == 'locating':
            if not self._prepared and self._delay('prepare', now, 1):
                self._prepared = True
                self._cancel()
                return Notice('卫戍引擎准备中', '正在连接模拟器。')
            return None
        self._cancel()
        if self._settled:
            return None
        if reason == 'scene_unbound' and status == 'waiting':
            if self._waiting != 'armed':
                return self._waiting_notice('ready', Notice('卫戍引擎已就绪', '进局后自动采集。'))
        if meta.get('listening') is True:
            return self._waiting_notice('emulator', Notice('等待模拟器启动', '启动模拟器后，卫戍引擎会自动连接。'))
        return None

    def _active(self, session: str, round_number: int | None, protocol: str, owner: str | None,
                now: float, *, host: bool = False, pc_memory: bool = False) -> Notice | None:
        if self.session != session:
            self.reset()
            self.session = session
        self._waiting = ''
        verified = protocol == 'capturing' and owner == session
        if self._linked and not self._interrupted and (self._protocol or not verified):
            self._cancel()
            return None
        round_label = f'第 {round_number} 回合' if type(round_number) is int and round_number > 0 else ''
        data_scope = round_label or '本局'
        if not self._linked:
            if protocol != 'disabled' and not verified and not self._delay('confirm', now, 1):
                return None
            self._cancel()
            self._linked = True
            self._protocol = verified
            if verified:
                prefix = f'{round_label} · ' if round_label else ''
                source = ('PC 只读内存采集已接入。' if pc_memory else
                          '本机网卡已接入本局协议。' if host else '内存和协议数据已接入。')
                return Notice('已连通本局', prefix + source, semantic='success')
            return Notice('已连通本局', f'正在采集{data_scope}数据。', semantic='success')
        self._cancel()
        if self._interrupted:
            self._interrupted = False
            self._protocol |= verified
            return Notice('卫戍采集已恢复', f'继续记录{data_scope}。', semantic='success')
        self._protocol = True
        return Notice('本局实时协议已接入', f'已开始采集{data_scope}协议数据。', semantic='success')

    def _loss(self, now: float) -> Notice | None:
        if not self._linked or self._interrupted:
            self._cancel()
            return None
        if not self._delay('loss', now, 3):
            return None
        self._cancel()
        self._interrupted = True
        return Notice('卫戍采集中断', '正在重连，本局记录已保留。', 'warn', 'warn')
