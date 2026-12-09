"""RNG 追踪服务: 连接 / 定位 / 轮询 / 地址缓存 / 快照 的一站式封装

与展示层完全解耦, 供控制台 UI / tkinter UI / 其他程序复用。

用法:

    from rng_service import RngService
    import time

    svc = RngService(prefer_role="imp")          # adb 后端 (默认, 免管理员)
    while not svc.attach():
        time.sleep(10)                            # 连接失败重试
    svc.locate()                                  # 缓存 -> 静态链 (-> 可选启发式)
    svc.start()                                   # 后台轮询线程
    ...
    snap = svc.snapshot(history_len=50, predict_len=12)
    # snap["engines"]    各引擎摘要 (label/cursor/total/rate/status)
    # snap["by_role"]    imp/trivial 两条引擎的详情，可同时展示两条序列
    # snap["selected"]   选中引擎详情: history(已消耗序列) + predictions(未来序列)
    #                    + cursor(游标, 指向下一个随机数位置) 等
    svc.stop()

测试/嵌入时可直接注入自己的 reader (实现 read/regions 即可, 如 FakeMem):

    svc = RngService(reader=my_reader, use_cache=False)

定位成功后地址缓存进 data/cache/ak_rng_cache.json (与 memscan.validate_engine 四重校验,
游戏重启自动失效); use_cache=False 时读写均禁用。
"""

import logging
import os
import sys
import threading
import time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tools.game_data import fingerprint
from tools.locator_cache import cache_path, is_address, locator_scope, read_cache, write_cache

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import memscan
from tracker import EngineTracker

CACHE_FILE = cache_path('ak_rng_cache.json')
_CACHE_KIND = 'rng_locator'
_MAX_CACHED_ENGINES = 4096
_LOG = logging.getLogger(__name__)
RESCAN_DELAY = 5.0     # 未定位到引擎时的自动重试间隔 (秒)
WATCH_INTERVAL = 2.0   # 静态槽看门狗周期 (秒): 检测新一局对象更换


def _valid_cached_engine(engine: object) -> bool:
    if not isinstance(engine, dict) or engine.get('kind') not in ('knuth', 'mt'):
        return False
    if type(engine.get('id')) is not int or not 0 <= engine['id'] < _MAX_CACHED_ENGINES:
        return False
    if (engine.get('role') not in ('', 'imp', 'trivial')
            or type(engine.get('paired')) is not bool):
        return False
    if not all(isinstance(engine.get(field), str) and len(engine[field]) <= 1024
               for field in ('cls', 'label')):
        return False
    return (all(is_address(engine.get(field)) and engine[field] for field in ('obj', 'array', 'cursor_addr'))
            and is_address(engine.get('watch_addr', 0)))


class RngService:
    """线程模型: start() 起后台轮询线程; 数据经 snapshot() 锁保护读取。"""

    def __init__(self, backend="adb", package="com.hypergryph.arknights",
                 adb_path=None, adb_serial=None, process_names=None, prefer_role="imp",
                 use_cache=True, allow_heuristic=False, poll_interval=0.005,
                 reader=None, on_status=None):
        self.backend = backend
        self.package = package
        self.adb_path = adb_path
        self.adb_serial = adb_serial
        self.process_names = process_names
        self.prefer_role = prefer_role
        self.use_cache = use_cache
        self.allow_heuristic = allow_heuristic
        self.poll_interval = poll_interval
        self.reader = reader                # 注入 reader 时跳过 attach
        self.process = ""
        self.via = ""
        self.status_msg = "初始化..."
        self._status_listener_lock = threading.RLock()
        self._on_status = on_status or (lambda m: None)
        self._lock = threading.Lock()
        self._trackers = {}                 # engine_id -> EngineTracker
        # locate() 会替换 tracker；先把每条角色的最近 600 次真实消耗合并到这里，
        # 防止关卡结束/新一局重扫时最后历史随旧 tracker 一起丢失。
        self._last_by_role = {}
        self._selected_id = None
        self._stop = threading.Event()
        self._rescan = threading.Event()
        self._rescan_lock = threading.Lock()
        self._rescan_due = None
        self._rescan_generation = 0
        self._thread = None
        self._lifecycle_lock = threading.Lock()
        self._reader_closed = False
        self._capture_policy = None

    def set_capture_policy(self, policy):
        """固定独立 RNG 轮询/投影策略，清除被关闭历史的公开缓存。"""
        with self._lock:
            self._capture_policy = policy
            if not policy.enabled('rng.history'):
                self._last_by_role.clear()
            for tracker in self._trackers.values():
                if isinstance(tracker, EngineTracker):
                    tracker.set_capture_policy(policy)

    # ---------------- 状态 ----------------

    def set_status_listener(self, callback=None):
        """替换状态观察者；``None`` 表示解绑并改为空操作。

        RngService 的生命周期可能长于负责初次定位的 UI worker。状态监听器
        因此必须能够在所有权转移时替换，不能永久捕获短生命周期 QObject。
        """
        with self._status_listener_lock:
            self._on_status = callback or (lambda _message: None)

    def _status(self, msg):
        self.status_msg = msg
        with self._status_listener_lock:
            listener = self._on_status
        try:
            listener(msg)
        except Exception:
            # 状态监听器属于展示/诊断边界；即使 Qt 对象已删除或第三方回调
            # 出错，也绝不能终止 RNG 定位及 polling thread。
            pass

    # ---------------- 连接 ----------------

    def attach(self):
        """连接一次 (成功 True); 重试策略由调用方决定。注入 reader 时恒 True。"""
        if self._stop.is_set():
            return False
        if self.reader is not None:
            return True
        if self.backend == "adb":
            try:
                from adb_reader import AdbReader
                reader = AdbReader.connect(
                    adb_path=self.adb_path, package=self.package,
                    status=self._status, adb_serial=self.adb_serial)
                with self._lifecycle_lock:
                    if self._stop.is_set():
                        close_reader = True
                    else:
                        self.reader = reader
                        self._reader_closed = False
                        close_reader = False
                if close_reader:
                    self._close_reader_resource(reader)
                    return False
                self.package = reader.mc.package
                self.adb_serial = reader.mc.adb_serial
                self.process = "%s / %s (pid %d)" % (
                    self.adb_serial, self.package, reader.mc.pid)
                return True
            except Exception as ex:
                self._status("adb 连接失败: %s" % ex)
                self.reader = None
                return False
        try:
            import pymem
        except ImportError:
            self._status("未安装 pymem")
            return False
        for name in (self.process_names or memscan.EMULATOR_PROCESSES):
            try:
                pm = pymem.Pymem(name)
                reader = memscan.PymemReader(pm)
                with self._lifecycle_lock:
                    if self._stop.is_set():
                        close_reader = True
                    else:
                        self.reader = reader
                        self._reader_closed = False
                        close_reader = False
                if close_reader:
                    self._close_reader_resource(reader)
                    return False
                self.process = name
                return True
            except Exception:
                continue
        self._status("未找到模拟器进程")
        return False

    # ---------------- 定位 ----------------

    def locate(self):
        """定位引擎并重建 tracker 组 (缓存优先, 成功写缓存)。"""
        if self._stop.is_set():
            return False
        self._status("扫描定位 RNG 引擎 ...")
        self._preserve_trackers()
        if self.backend == "adb" and self.reader is not None:
            try:
                self.reader.ensure_alive(status=self._status)
            except Exception:
                pass
        engines = self._try_cache() if self.use_cache else []
        if engines:
            self.via = "cache"
        else:
            try:
                if self.allow_heuristic:
                    engines, self.via = memscan.locate_engines(
                        self.reader, status=self._status)
                else:
                    # 默认只走静态链: 未开战时启发式会捞到几百个无关 System.Random
                    engines = memscan.locate_battle_random(
                        self.reader, status=self._status)
                    self.via = "static-chain"
            except Exception as ex:
                self._status("扫描异常: %s" % ex)
                return False
            if self._stop.is_set():
                return False
            if engines and self.use_cache:
                self._save_cache(engines)
        if self._stop.is_set():
            return False
        with self._lock:
            self._trackers = {e["id"]: EngineTracker(self.reader, e) for e in engines}
            if self._capture_policy is not None:
                for tracker in self._trackers.values():
                    tracker.set_capture_policy(self._capture_policy)
            self._selected_id = None
            for t in self._trackers.values():
                if t.engine["role"] == self.prefer_role:
                    self._selected_id = t.engine["id"]
                    break
            if self._selected_id is None and self._trackers:
                self._selected_id = next(iter(self._trackers))
        if not engines:
            self._status("未定位到引擎 (未开战?) — %d 秒后自动重试" % RESCAN_DELAY)
            self.request_rescan(RESCAN_DELAY)
            return False
        sel = self._trackers.get(self._selected_id)
        self._status("定位方式=%s, 跟踪引擎 #%d: %s" %
                     (self.via, self._selected_id, sel.engine["label"]))
        return True

    def _preserve_trackers(self):
        with self._lock:
            trackers = list(self._trackers.values())
        for tracker in trackers:
            role = tracker.engine.get("role")
            if not role:
                continue
            data = tracker.snapshot(600, 0)
            old = self._last_by_role.get(role)
            if old is None or data.get("total", 0) >= old.get("total", 0):
                self._last_by_role[role] = data

    def _locator_scope(self) -> str:
        memory = getattr(self.reader, 'mc', None)
        process = getattr(self.reader, 'pm', None)
        return locator_scope(fingerprint(), {
            'backend': self.backend, 'allow_heuristic': self.allow_heuristic,
            'package': getattr(memory, 'package', self.package),
            'adb_serial': getattr(memory, 'adb_serial', self.adb_serial),
            'pid': getattr(memory, 'pid', getattr(process, 'process_id', None)),
            'process_instance': getattr(memory, 'process_instance', None),
        })

    def _try_cache(self):
        """先核验缓存归属，再逐项检查当前引擎。"""
        try:
            data = read_cache(CACHE_FILE, _CACHE_KIND, self._locator_scope())
        except FileNotFoundError:
            return []
        except (OSError, ValueError, TypeError, RecursionError):
            _LOG.debug('无法读取随机数定位缓存', exc_info=True)
            return []
        engines = data.get('engines') if data else None
        if not isinstance(engines, list) or len(engines) > _MAX_CACHED_ENGINES:
            return []
        ok = []
        for e in engines:
            if _valid_cached_engine(e) and memscan.validate_engine(self.reader, e):
                ok.append({**e, 'via': 'cache'})
        if ok:
            self._status("地址缓存命中 (%d 个引擎), 跳过扫描" % len(ok))
        return ok

    def _save_cache(self, engines):
        if len(engines) > _MAX_CACHED_ENGINES:
            return
        try:
            write_cache(CACHE_FILE, _CACHE_KIND, self._locator_scope(), {'engines': engines})
        except (OSError, ValueError, TypeError, RecursionError):
            _LOG.debug('未保存随机数定位缓存', exc_info=True)

    # ---------------- 轮询 ----------------

    def start(self):
        """启动后台轮询线程 (幂等)。"""
        with self._lifecycle_lock:
            if self._thread and self._thread.is_alive():
                return True
            # stop() 会释放进程句柄/TCP 通道，服务实例按一次性生命周期使用。
            # UI 的重新扫描本来就会新建 RngService，拒绝复活旧实例可避免旧的
            # 延迟重扫线程或已关闭 reader 被再次使用。
            if self._reader_closed:
                return False
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._poll_loop, name="ak-rng-poll", daemon=True)
            self._thread.start()
        return True

    @staticmethod
    def _close_reader_resource(reader):
        """尽力释放不同 reader 后端，并打断可能阻塞的 memsrv recv。

        首选 reader 自己的 close()。旧版/测试 reader 没有统一接口时，兼容
        ``chan``/``_chan``、``mc`` 以及 pymem 的 ``close_process()``。
        所有关闭操作都必须允许重复调用且不能阻止后续资源继续回收。
        """
        if reader is None:
            return
        close = getattr(reader, "close", None)
        if callable(close):
            try:
                close()
                return
            except Exception:
                pass

        seen = set()
        for name in ("chan", "_chan", "mc"):
            resource = getattr(reader, name, None)
            if resource is None or id(resource) in seen:
                continue
            seen.add(id(resource))
            closer = getattr(resource, "close", None)
            if callable(closer):
                try:
                    closer()
                except Exception:
                    pass

        pm = getattr(reader, "pm", None)
        close_process = getattr(pm, "close_process", None)
        if callable(close_process):
            try:
                close_process()
            except Exception:
                pass

    def stop(self, timeout=2.0):
        """停止轮询并释放 reader；重复调用安全。

        先关闭 reader/TCP 通道以唤醒阻塞读取，再有限时等待轮询线程退出。
        从轮询线程自身调用时不会 self-join。返回值表示线程是否已经结束；
        等待时间始终有界，``timeout=None`` 仍使用默认的 2 秒上限。
        """
        self._stop.set()
        with self._rescan_lock:
            self._rescan_generation += 1
            self._rescan_due = None
            self._rescan.clear()
        with self._lifecycle_lock:
            thread = self._thread
            if self._reader_closed:
                reader = None
            else:
                reader = self.reader
                self._reader_closed = True
        self._close_reader_resource(reader)

        current = threading.current_thread()
        if thread is not None and thread is not current and thread.is_alive():
            try:
                wait = 2.0 if timeout is None else max(0.0, float(timeout))
                thread.join(wait)
            except (RuntimeError, ValueError):
                # 尚未 start 或解释器关闭阶段；状态在下方统一判断。
                pass
        # self-call 只负责发出停止请求，函数返回时当前线程显然仍存活，因而
        # 不能谎报“已经结束”；它会在 stop() 返回后自然退出 _poll_loop。
        stopped = thread is None or not thread.is_alive()
        if stopped:
            self._preserve_trackers()
        return stopped

    def request_rescan(self, delay=0):
        """安排一次重扫；已有更早任务时去重，更紧急的请求会替换较晚任务。"""
        delay = max(0.0, float(delay))
        due = time.monotonic() + delay
        with self._rescan_lock:
            if self._stop.is_set() or self._rescan.is_set():
                return False
            if self._rescan_due is not None and self._rescan_due <= due:
                return False
            self._rescan_generation += 1
            generation = self._rescan_generation
            self._rescan_due = due

        def fire():
            remaining = max(0.0, due - time.monotonic())
            if remaining and self._stop.wait(remaining):
                return
            with self._rescan_lock:
                if (self._stop.is_set()
                        or generation != self._rescan_generation):
                    return
                self._rescan_due = None
                self._rescan.set()

        if delay == 0:
            fire()
        else:
            threading.Thread(target=fire, daemon=True).start()
        return True

    def _poll_loop(self):
        last_watch = 0.0
        while not self._stop.is_set():
            policy = self._capture_policy
            if policy is not None:
                from backend.app.field_policy import FIELD_REGISTRY
                if not any(policy.enabled(spec.id) for spec in FIELD_REGISTRY.values()
                           if spec.domain == 'rng'):
                    # 全域停采后连状态/看门狗专属读也暂停，恢复时重新采当前值。
                    self._stop.wait(max(self.poll_interval, 0.05))
                    continue
            if self._rescan.is_set():
                self._rescan.clear()
                self.locate()
            for t in self.trackers():
                if self._stop.is_set():
                    break
                try:
                    r = t.poll()
                    if r is None:
                        if self.request_rescan(1.5):
                            self._status("引擎 #%d 状态丢失 (换种子/新一局), 重扫..."
                                         % t.engine["id"])
                except Exception:
                    pass
            now = time.time()
            if now - last_watch >= WATCH_INTERVAL:
                last_watch = now
                self._watch_objects()
            self._stop.wait(self.poll_interval)

    def _watch_objects(self):
        """静态槽反查: 重新开战后 BattleController 静态字段指向新建的
        wrapper+引擎对象, 旧对象内存原样残留时轮询观测不到变化 (既不消耗
        也不 lost) —— 必须比对静态槽当前指向才能发现。"""
        for t in self.trackers():
            wa = t.engine.get("watch_addr")
            if not wa:
                continue
            try:
                cur = memscan.resolve_engine_obj(self.reader, wa)
            except Exception:
                continue
            if cur is not None and cur != t.engine["obj"]:
                if self.request_rescan(0.5):
                    self._status("检测到引擎对象更换 (新一局), 重新定位 ...")
                return

    # ---------------- 数据 (展示层读取入口) ----------------

    def trackers(self):
        with self._lock:
            return list(self._trackers.values())

    def selected(self):
        with self._lock:
            return self._trackers.get(self._selected_id)

    def select(self, engine_id):
        with self._lock:
            if engine_id in self._trackers:
                self._selected_id = engine_id
                return True
        return False

    def select_role(self, role):
        """按角色选引擎 ("imp"=关键随机 / "trivial"=表现随机)。"""
        with self._lock:
            for eid, t in self._trackers.items():
                if t.engine["role"] == role:
                    self._selected_id = eid
                    return True
        return False

    def snapshot(self, history_len=50, predict_len=12):
        """一帧完整展示数据。

        ``selected`` 保留给现有单引擎界面；``by_role`` 同时提供 ``imp``
        （战斗随机）和 ``trivial``（表现随机）的历史、预测与游标。
        """
        with self._lock:
            trackers = list(self._trackers.values())
            sel = self._trackers.get(self._selected_id)
            sel_id = self._selected_id
            preserved = dict(self._last_by_role)
            policy = self._capture_policy
        if policy is not None:
            if not policy.enabled('rng.predictions'):
                predict_len = 0
            if not policy.enabled('rng.history'):
                history_len = 0
        engines = []
        for t in trackers:
            s = t.snapshot(0, 0)
            if policy is not None and s.get('collectionState') == 'unavailable':
                return {'policyGeneration': policy.generation,
                        'collectionState': 'unavailable',
                        'reason': 'awaiting_current_generation_read'}
            engines.append({k: s[k] for k in
                            ("id", "label", "role", "cursor", "total", "rate", "status")})

        # 静态链正常情况下每个角色恰好一个引擎。启发式扫描可能返回同角色的
        # 多个候选；这里沿用定位顺序，只为每个角色生成一份昂贵的预测详情。
        role_trackers = {}
        for t in trackers:
            role = t.engine.get("role")
            if role and role not in role_trackers:
                role_trackers[role] = t

        details = {}

        def detail_for(tracker):
            if tracker is None:
                return None
            engine_id = tracker.engine["id"]
            if engine_id not in details:
                details[engine_id] = tracker.snapshot(history_len, predict_len)
            return details[engine_id]

        by_role = {}
        for role, tracker in role_trackers.items():
            current = detail_for(tracker)
            if policy is not None and current.get('collectionState') == 'unavailable':
                return {'policyGeneration': policy.generation,
                        'collectionState': 'unavailable',
                        'reason': 'awaiting_current_generation_read'}
            cached = preserved.get(role)
            if cached and current and cached.get("id") == current.get("id"):
                merged = {
                    item.get("seq"): item for item in cached.get("history", ())
                    if item.get("seq") is not None
                }
                for item in current.get("history", ()):
                    if item.get("seq") is not None:
                        merged[item["seq"]] = item
                current = dict(current)
                current["history"] = [
                    merged[key] for key in sorted(merged)[-history_len:]
                ] if history_len else []
            by_role[role] = current
        result = {
            "process": self.process,
            "via": self.via,
            "status": self.status_msg,
            "engines": engines,
            "selected_id": sel_id,
            "selected": detail_for(sel),
            "by_role": by_role,
            "collectionState": "current",
        }
        if policy is not None:
            from backend.app.field_policy import project_payload
            result = project_payload('rng', result, policy, layer='collect')
            # engines 为旧桌面摘要列表，适用同一叶策略，避免旁路公开。
            result['engines'] = [
                {key: value for key, value in engine.items()
                 if policy.enabled('rng.' + key)} for engine in engines
            ]
            result['policyGeneration'] = policy.generation
            if self._capture_policy is not policy:
                # 用户切换期间产生的聚合结果不能拿新代际标签发布。下一调用重采，
                # 这里不递归重试，避免高频切换使展示线程一直等待。
                return {'policyGeneration': self._capture_policy.generation,
                        'collectionState': 'unavailable',
                        'reason': 'policy_changed_during_snapshot'}
        return result
