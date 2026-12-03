"""Own the native PC read connection on the general memory worker."""

from contextlib import ExitStack
from dataclasses import dataclass
import os
from threading import Lock
from time import monotonic

import psutil

from tools.pc_battle import (PC_IMAGE, InconsistentPcFrame, NoPcBattle, PcBattleReader,
                             PcBattleSample, UnsupportedPcLayout)
from tools.pc_memory import WindowsProcessMemory, query_process_image

from .host_access import close_handle
from .pc_authorization import PcReadAuthorization


@dataclass(frozen=True, slots=True)
class PcCaptureResult:
    state: str
    message: str
    sample: PcBattleSample | None = None
    process: tuple[int, float, int] | None = None
    domains: dict | None = None


class PcCapture:
    def __init__(self):
        self._access = PcReadAuthorization()
        self._lock = Lock()
        self._revision = 0
        self._active = False
        self._status = {'state': 'idle', 'message': ''}
        # Only the memory worker accesses the connection and retry variables.
        self._seen_revision = None
        self._prompted = False
        self._retry_at = 0.
        self._connection = ExitStack()
        self._reader = None
        self._process = None
        self._binding_generation = 0
        self._detail_schedule = {}

    def configure(self, active):
        with self._lock:
            self._active = active
            self._revision += 1
            self._status = ({'state': 'scanning', 'message': '正在扫描 PC 客户端…'} if active
                            else {'state': 'idle', 'message': ''})

    def status(self):
        with self._lock:
            return dict(self._status)

    def release(self):
        self._reader = None
        self._process = None
        self._detail_schedule.clear()
        self._connection.close()

    def suspend_worker(self):
        if self._seen_revision is not None:
            self.release()
            self._seen_revision = None

    def close(self):
        return self._access.close()

    def is_current(self, revision):
        with self._lock:
            return self._active and revision == self._revision

    def poll(self, policy, predict_count, detail_requests=None):
        with self._lock:
            if not self._active:
                return None
            revision = self._revision
        if revision != self._seen_revision:
            self.release()
            self._seen_revision = revision
            self._prompted = False
            self._retry_at = 0.
        if monotonic() < self._retry_at:
            return None
        try:
            if self._reader is None:
                self._reader, waiting = self._connect(revision)
                if waiting is not None:
                    self._retry_at = monotonic() + .5
                    return self._result(revision, waiting)
            sample = self._reader.read(policy)
            now = monotonic()
            due = {}
            for topic, request in (detail_requests or {}).items():
                rate = request['rateHz']
                scope = (rate, request['scopeAll'], frozenset(request['ids']), policy.generation)
                previous, captured_at = self._detail_schedule.get(topic, (None, 0.))
                if scope != previous or (rate and now - captured_at >= 1 / rate):
                    due[topic] = request
                    self._detail_schedule[topic] = scope, now
            sample, domains = self._reader.read_domains(sample, policy, predict_count, due)
            for topic in due:
                if domains.get(topic, {}).get('reason') == 'frame_inconsistent':
                    self._detail_schedule.pop(topic, None)
            result = PcCaptureResult('current', 'PC 战局采集中', sample, self._process, domains)
        except NoPcBattle as error:
            self._detail_schedule.clear()
            self._retry_at = monotonic() + .25
            result = PcCaptureResult('waiting_battle', str(error))
        except InconsistentPcFrame as error:
            result = PcCaptureResult('frame_inconsistent', str(error))
        except (UnsupportedPcLayout, KeyError) as error:
            self.release()
            self._retry_at = monotonic() + 5.
            result = PcCaptureResult('unsupported_layout', str(error))
        except (OSError, ValueError, psutil.Error) as error:
            self.release()
            self._retry_at = monotonic() + .75
            result = PcCaptureResult('read_failed', f'PC 读取失败：{error}')
        return self._result(revision, result)

    def _result(self, revision, result):
        with self._lock:
            if not self._active or revision != self._revision:
                return None
            self._status = {'state': result.state, 'message': result.message}
        return revision, result

    def _connect(self, revision):
        if os.name != 'nt':
            raise UnsupportedPcLayout('PC 客户端采集仅适用于 Windows x64')
        matches = [proc.pid for proc in psutil.process_iter(['name'])
                   if (proc.info['name'] or '').casefold() == PC_IMAGE.casefold()]
        if len(matches) != 1:
            message = '等待启动 PC 客户端' if not matches else '检测到多个 PC 客户端，请保留一个实例'
            return None, PcCaptureResult('waiting_game', message)
        pid = matches[0]
        process = psutil.Process(pid)
        target = {'pid': pid, 'created': process.create_time(), 'name': process.name()}
        image = query_process_image(pid)
        if image.name.casefold() != PC_IMAGE.casefold():
            return None, PcCaptureResult('waiting_game', 'PC 客户端正在重启')
        try:
            memory = self._connection.enter_context(WindowsProcessMemory.open(pid, expected_image=image))
        except OSError as error:
            if getattr(error, 'winerror', None) != 5:
                raise
            if not self._access.matches(image):
                return None, PcCaptureResult('needs_authorization', 'PC 安装位置已变化，请重启工具包重新授权')
            granted = self._access.open_process(target, image)
            if granted is None:
                return None, self._authorize(target, image, revision)
            self._connection.callback(close_handle, granted)
            memory = self._connection.enter_context(WindowsProcessMemory.borrow(granted, expected_image=image))
        reader = PcBattleReader.bind(memory, image)
        if psutil.Process(pid).create_time() != target['created']:
            raise OSError('PC 客户端进程已重启')
        self._binding_generation += 1
        self._process = pid, target['created'], self._binding_generation
        return reader, None

    def _authorize(self, target, image, revision):
        with self._lock:
            if not self._active or revision != self._revision:
                return PcCaptureResult('idle', '')
            status = self._access.status()
            if status == 'granted':
                return PcCaptureResult('waiting_game', '正在重连已授权的 PC 客户端…')
            if status == 'pending':
                self._prompted = True
                return PcCaptureResult('authorizing', '请在 Windows 中确认本次只读授权')
            if not self._prompted:
                self._access.authorize(target, image)
                self._prompted = True
                return PcCaptureResult('authorizing', '请在 Windows 中确认本次只读授权')
            return PcCaptureResult('needs_authorization', '无法取得 PC 只读权限，请重新扫描以重试授权')
