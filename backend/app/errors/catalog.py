"""The Timeline error catalog.

Rules enforced by tests:
  * every code is unique and stable (never renamed, never reused);
  * every code carries a user label, a collection state and a runbook anchor;
  * legacy ``reason`` strings map to exactly one code, so old payload consumers
    keep working while new consumers read ``code``.
"""
from __future__ import annotations

from .specs import ErrorSpec

_DOC = 'docs/webui/ERRORS.md'

SPECS: tuple[ErrorSpec, ...] = (
    # --- device / adb -------------------------------------------------------
    ErrorSpec(
        code='ADB.ROOT_MISSING', domain='adb', severity='error', state='unavailable',
        label='请开启模拟器 Root', retryable=True, action='enable_adb_root',
        hint='MuMu 设置里开启 Root 后，点「模拟器 → 获取 Root」或重启模拟器；本工具不会自动重启 adbd。',
        public=True, docs=_DOC,
    ),
    ErrorSpec(
        code='ADB.DEVICE_NOT_SELECTED', domain='adb', severity='warn', state='waiting',
        label='请先选择模拟器', retryable=True, action='select_device',
        hint='在运行设置中选择在线设备后重试。', public=True, docs=_DOC,
    ),
    ErrorSpec(
        code='ADB.DEVICE_OFFLINE', domain='adb', severity='error', state='unavailable',
        label='模拟器已离线', retryable=True, action='check_emulator',
        hint='确认模拟器仍在运行，且 adb 地址与当前实例一致。', public=True, docs=_DOC,
    ),
    ErrorSpec(
        code='ADB.EMULATOR_NOT_RUNNING', domain='adb', severity='warn', state='waiting',
        label='等待模拟器启动', retryable=True, action='start_emulator',
        hint='会自动监听默认模拟器地址；3 分钟仍未发现，请在“运行设置 → ADB”中手动选择设备连接。',
        public=True, docs=_DOC,
    ),
    ErrorSpec(
        code='ADB.ADDRESS_INVALID', domain='adb', severity='error', state='unavailable',
        label='ADB 地址无效', retryable=False, action='select_device',
        hint='重新选择设备；手工填写时确认端口未被其他实例占用。', public=True, docs=_DOC,
    ),
    ErrorSpec(
        code='ADB.FORWARD_FAILED', domain='adb', severity='error', state='unavailable',
        label='ADB 转发失败', retryable=True, action='retry_or_restart',
        hint='端口可能被占用或 adb server 异常；重启 adb 后重试。', public=True, docs=_DOC,
    ),
    ErrorSpec(
        code='ADB.PROBE_FAILED', domain='adb', severity='warn', state='waiting',
        label='设备状态待确认', retryable=True, action='check_emulator',
        hint='工具包会重新探测设备。持续出现时检查模拟器和 ADB 配置。', public=True, docs=_DOC,
    ),
    # --- engine ------------------------------------------------------------
    ErrorSpec(
        code='ENGINE.BINARY_MISSING', domain='engine', severity='error', state='waiting',
        label='缺少卫戍引擎', retryable=True, action='build_engine',
        hint='源码运行时先构建 tools/garrison_engine；发布版应随包附带。',
        public=True, docs=_DOC,
    ),
    ErrorSpec(
        code='ENGINE.IPC_FAILED', domain='engine', severity='error', state='unavailable',
        label='卫戍引擎已断开', retryable=True, action='retry_or_restart',
        hint='引擎进程可能已退出；等待自动重连，持续失败时重启程序。',
        public=True, docs=_DOC,
    ),
    ErrorSpec(
        code='ENGINE.ARCH_UNSUPPORTED', domain='engine', severity='error',
        state='unavailable', label='模拟器架构不支持',
        retryable=False, action='switch_emulator',
        hint='切换到受支持的 Android 架构，或重新构建对应的设备端程序。',
        public=True, docs=_DOC,
    ),
    ErrorSpec(
        code='ENGINE.WORKER_CRASH_LOOP', domain='engine', severity='error', state='unavailable',
        label='采集已暂停', retryable=False, action='send_diagnostics',
        hint='导出诊断包并附上本会话日志，避免继续重试掩盖首个堆栈。',
        public=True, docs=_DOC,
    ),
    # --- capture -----------------------------------------------------------
    ErrorSpec(
        code='CAPTURE.NPCAP_MISSING', domain='capture', severity='warn', state='unavailable',
        label='未检测到 Npcap 驱动', action='install_npcap', public=True, docs=_DOC,
        hint='打开运行设置中的依赖管理，安装 Npcap 后重新检测。',
    ),
    ErrorSpec(
        code='CAPTURE.PC_AUTH_REQUIRED', domain='capture', severity='warn', state='waiting',
        label='请确认只读授权', action='authorize_pc', public=True, docs=_DOC,
        hint='在 Windows 中确认提示。需要重新发起时切回模拟器，再切换到 PC 端。',
    ),
    ErrorSpec(
        code='CAPTURE.PC_AUTH_CANCELLED', domain='capture', severity='warn', state='unavailable',
        label='只读授权已取消', action='authorize_pc', public=True, docs=_DOC,
        hint='切回模拟器，再切换到 PC 端重新发起授权。',
    ),
    ErrorSpec(
        code='CAPTURE.PC_AUTH_TIMEOUT', domain='capture', severity='warn', state='unavailable',
        label='只读授权已超时', action='authorize_pc', public=True, docs=_DOC,
        hint='切回模拟器，再切换到 PC 端并及时确认 Windows 提示。',
    ),
    ErrorSpec(
        code='CAPTURE.PC_AUTH_IPC_FAILED', domain='capture', severity='error', state='unavailable',
        label='只读授权连接断开', action='authorize_pc', public=True, docs=_DOC,
        hint='切回模拟器，再切换到 PC 端。持续失败时导出诊断包。',
    ),
    ErrorSpec(
        code='CAPTURE.PC_PLATFORM_UNSUPPORTED', domain='capture', severity='error', state='unavailable',
        label='请切换至模拟器', retryable=False, action='switch_emulator', public=True, docs=_DOC,
        hint='PC 端采集需要受支持的 Windows x64 环境。',
    ),
    ErrorSpec(
        code='CAPTURE.NPCAP_PERMISSION', domain='capture', severity='warn', state='unavailable',
        label='Npcap 网卡访问受限', action='check_npcap_permissions', public=True, docs=_DOC,
        hint='检查 Npcap 的管理员访问限制，并使用有权限的账户启动工具包。',
    ),
    ErrorSpec(
        code='CAPTURE.NOT_IN_MATCH', domain='capture', severity='info', state='waiting',
        label='等待进入对局', retryable=True, action='enter_match',
        hint='进入卫戍协议战备或对局后会自动识别。', public=True, docs=_DOC,
    ),
    ErrorSpec(
        code='CAPTURE.SCENE_FINISHED', domain='capture', severity='info', state='waiting',
        label='本局已结束', retryable=True, action='wait_next_match',
        hint='结算后本地记录保留到下一局开始。', public=True, docs=_DOC,
    ),
    ErrorSpec(
        code='CAPTURE.READ_TIMEOUT', domain='capture', severity='warn', state='unavailable',
        label='等待读取重试', retryable=True, action='retry_or_restart',
        hint='本次采样超时，已撤回过期字段。持续发生时可导出诊断日志。', public=True, docs=_DOC,
    ),
    ErrorSpec(
        code='CAPTURE.READ_FAILED', domain='capture', severity='error', state='unavailable',
        label='读取失败', retryable=True, action='retry_or_restart',
        hint='设备繁忙或对象已释放时会短暂失败；持续出现请附诊断包。',
        public=True, docs=_DOC,
    ),
    ErrorSpec(
        code='CAPTURE.SCENE_PENDING', domain='capture', severity='info', state='waiting',
        label='对局载入中', retryable=True, action='none',
        hint='切场或进局瞬间绑定对象尚未就绪，属正常过渡，下一轮会自动重试。',
        public=True, docs=_DOC,
    ),
    ErrorSpec(
        code='CAPTURE.FRAME_INCONSISTENT', domain='capture', severity='warn', state='unavailable',
        label='读取跨帧，已跳过', retryable=True, action='none',
        hint='守卫拒绝属于正常保护，下一轮会自动重读；不被计入采集率。',
        public=True, docs=_DOC,
    ),
    ErrorSpec(
        code='CAPTURE.SOURCE_UNAVAILABLE', domain='capture', severity='warn', state='unavailable',
        label='来源暂不可用', retryable=True, action='none',
        hint='字段级不可用，不代表整轮失败；保留上一帧来源信息。',
        public=True, docs=_DOC,
    ),
    ErrorSpec(
        code='CAPTURE.NOT_COLLECTED', domain='capture', severity='info', state='not_collected',
        label='字段未启用', retryable=False, action='enable_field',
        hint='在字段策略中启用后重新采集。', public=True, docs=_DOC,
    ),
    ErrorSpec(
        code='CAPTURE.DETAIL_READ_FAILED', domain='capture', severity='warn', state='unavailable',
        label='详情读取失败', retryable=True, action='none',
        hint='主表数据不受影响；详情会在下一轮重试。',
        public=True, docs=_DOC,
    ),
    ErrorSpec(
        code='CAPTURE.SOURCE_STOPPED', domain='capture', severity='info', state='unavailable',
        label='采集已停止', retryable=True, action='start_capture',
        hint='引擎或采集开关关闭；重新启用后自动恢复。', public=True, docs=_DOC,
    ),
    # --- contract / data ---------------------------------------------------
    ErrorSpec(
        code='CONTRACT.SCHEMA_INVALID', domain='contract', severity='error', state='unavailable',
        label='字段契约异常', retryable=False, action='send_diagnostics',
        hint='契约与代码版本不一致；附带诊断包反馈。', public=True, docs=_DOC,
    ),
    ErrorSpec(
        code='CONTRACT.UNSUPPORTED_BY_SOURCE', domain='contract', severity='info',
        state='unavailable', label='来源不支持', retryable=False, action='none',
        hint='属于合法不可用，不会用默认值填充。', public=True, docs=_DOC,
    ),
    ErrorSpec(
        code='DATA.OFFSETS_MISMATCH', domain='data', severity='error', state='unavailable',
        label='偏移包不匹配', retryable=True, action='update_offsets',
        hint='使用对应版本的 generated_offsets 重新解包。', public=True, docs=_DOC,
    ),
    ErrorSpec(
        code='DATA.NOT_PROVIDED', domain='data', severity='info', state='unavailable',
        label='游戏未提供', retryable=False, action='none',
        hint='保留为空，不用推测值替代。', public=True, docs=_DOC,
    ),
    ErrorSpec(
        code='DATA.RESOURCE_MISSING', domain='data', severity='info', state='unavailable',
        label='所选版本未提供此资源', retryable=False, action='check_resources',
        hint='查看已安装资源版本及其清单。', public=True, docs=_DOC,
    ),
    ErrorSpec(
        code='DATA.RESOURCE_INVALID', domain='data', severity='error', state='unavailable',
        label='资源内容校验失败', retryable=False, action='check_resources',
        hint='重新导入完整资源包，或选择已通过校验的资源版本。', public=True, docs=_DOC,
    ),
    ErrorSpec(
        code='DATA.RESOURCE_INCOMPATIBLE', domain='data', severity='warn', state='unavailable',
        label='资源版本与工具包不兼容', retryable=False, action='check_resources',
        hint='选择兼容资源包，或升级微风的工具包。', public=True, docs=_DOC,
    ),
    # --- storage / ui ------------------------------------------------------
    ErrorSpec(
        code='STORAGE.CAPACITY_EXCEEDED', domain='storage', severity='warn', state='unavailable',
        label='请检查存储配额与可用空间', retryable=False, action='check_disk',
        hint='在存储设置核对已用容量和剩余空间，整理后重试。', public=True, docs=_DOC,
    ),
    ErrorSpec(
        code='UI.CAPACITY_EXCEEDED', domain='ui', severity='warn', state='unavailable',
        label='已达到运行时资源上限', retryable=False, action='check_resources',
        hint='等待其他操作结束后重试。持续出现时请缩小单次请求或导入规模。',
        public=True, docs=_DOC,
    ),
    ErrorSpec(
        code='STORAGE.ARCHIVE_SYNC_FALLBACK', domain='storage', severity='warn', state='ok',
        label='战报改为同步保存', retryable=True,
        hint='归档线程启动失败，当前调用会完成写入。反复发生时检查线程资源。',
        docs=_DOC,
    ),
    ErrorSpec(
        code='STORAGE.WRITE_FAILED', domain='storage', severity='error', state='unavailable',
        label='写入失败，请检查磁盘', retryable=True, action='check_disk',
        hint='检查磁盘空间与目录写权限；路径默认位于程序同目录。',
        public=True, docs=_DOC,
    ),
    ErrorSpec(
        code='UI.EXPORT_FAILED', domain='ui', severity='error', state='unavailable',
        label='导出失败', retryable=True, action='retry',
        hint='目标文件可能被占用；关闭后重试。', public=True, docs=_DOC,
    ),
    ErrorSpec(
        code='STORAGE.READ_FAILED', domain='storage', severity='error', state='unavailable',
        label='读取本地文件失败', retryable=True, action='check_disk',
        hint='检查目录权限和文件完整性后重试。', public=True, docs=_DOC,
    ),
    ErrorSpec(
        code='STORAGE.MIGRATION_FAILED', domain='storage', severity='error', state='unavailable',
        label='数据迁移失败', retryable=True, action='check_disk',
        hint='检查目标目录是否可写及磁盘空间。', public=True, docs=_DOC,
    ),
    ErrorSpec(
        code='UI.DESKTOP_BACKEND_FAILED', domain='ui', severity='error', state='unavailable',
        label='桌面服务连接失败', retryable=True, action='restart',
        hint='检查本地服务和端口后重新打开工具包。', public=True, docs=_DOC,
    ),
    ErrorSpec(
        code='UI.DESKTOP_WINDOW_FAILED', domain='ui', severity='error', state='unavailable',
        label='桌面窗口操作失败', retryable=True, action='reopen',
        hint='重新打开窗口；反复出现时导出诊断。', public=True, docs=_DOC,
    ),
    ErrorSpec(
        code='UI.DESKTOP_DATA_FAILED', domain='ui', severity='error', state='unavailable',
        label='桌面数据操作失败', retryable=True, action='check_files',
        hint='检查数据目录和版本文件后重试。', public=True, docs=_DOC,
    ),
    ErrorSpec(
        code='UI.DESKTOP_DEPENDENCY_FAILED', domain='ui', severity='error', state='unavailable',
        label='桌面依赖操作失败', retryable=True, action='check_dependency',
        hint='在运行设置的依赖管理中检查驱动状态和原厂安装文件。', public=True, docs=_DOC,
    ),
    ErrorSpec(
        code='UI.WEBSOCKET_FAILED', domain='ui', severity='error', state='unavailable',
        label='实时接口服务异常', retryable=True, action='check_port',
        hint='检查监听端口并重新开启服务。', public=True, docs=_DOC,
    ),
    ErrorSpec(
        code='UI.HOST_DISCONNECTED', domain='ui', severity='warn', state='unavailable',
        label='桌面通信已中断', retryable=True, action='restart',
        hint='重新打开桌面工具包以恢复通信。', public=True, docs=_DOC,
    ),
    ErrorSpec(
        code='UI.CALLBACK_FAILED', domain='ui', severity='error', state='unavailable',
        label='状态更新失败', retryable=True, action='reopen',
        hint='重新打开界面；仍然失败时导出诊断。', public=True, docs=_DOC,
    ),
    ErrorSpec(
        code='UI.PREFERENCE_UNAVAILABLE', domain='ui', severity='warn', state='unavailable',
        label='界面偏好暂不可用', retryable=True, action='retry',
        hint='检查可用空间和配置权限。', public=True, docs=_DOC,
    ),
    ErrorSpec(
        code='UI.ASSET_UNAVAILABLE', domain='ui', severity='warn', state='unavailable',
        label='界面资源暂不可用', retryable=True, action='reload',
        hint='刷新界面；仍然出现时检查安装文件和自定义素材。', public=True, docs=_DOC,
    ),
    ErrorSpec(
        code='UI.REQUEST_FAILED', domain='ui', severity='warn', state='unavailable',
        label='本地请求未完成', retryable=True, action='retry',
        hint='确认工具包服务在线后再试。', public=True, docs=_DOC,
    ),
    ErrorSpec(
        code='UI.COMMAND_OUTCOME_UNKNOWN', domain='ui', severity='warn', state='unavailable',
        label='操作已开始，请先查看结果', retryable=False, action='check_result',
        hint='主线程已接手。检查当前状态，避免重复提交。', public=True, docs=_DOC,
    ),
    ErrorSpec(
        code='UI.REQUEST_REJECTED', domain='ui', severity='warn', state='unavailable',
        label='请求未被接受', retryable=True, action='check_input',
        hint='检查输入或刷新页面后重试。', public=True, docs=_DOC,
    ),
    ErrorSpec(
        code='UI.ACTION_FAILED', domain='ui', severity='error', state='unavailable',
        label='工具包操作失败', retryable=True, action='send_diagnostics',
        hint='重试；持续失败时导出诊断。', public=True, docs=_DOC,
    ),
)

BY_CODE: dict[str, ErrorSpec] = {spec.code: spec for spec in SPECS}

# Legacy snapshot ``reason`` vocabulary. Values stay byte-identical on the wire;
# only the mapping to a stable code is new.
LEGACY_REASONS: dict[str, str] = {
    'engine_missing': 'ENGINE.BINARY_MISSING',
    'device_not_selected': 'ADB.DEVICE_NOT_SELECTED',
    'device_not_running': 'ADB.EMULATOR_NOT_RUNNING',
    'emulator_not_running': 'ADB.EMULATOR_NOT_RUNNING',
    'address_invalid': 'ADB.ADDRESS_INVALID',
    'scene_unbound': 'CAPTURE.NOT_IN_MATCH',
    'scene_finished': 'CAPTURE.SCENE_FINISHED',
    'scene_pending': 'CAPTURE.SCENE_PENDING',
    'binding_invalid': 'CAPTURE.READ_FAILED',
    'character_read_failed': 'CAPTURE.READ_FAILED',
    'read_failed': 'CAPTURE.READ_FAILED',
    'inconsistent_capture': 'CAPTURE.FRAME_INCONSISTENT',
    'frame_inconsistent': 'CAPTURE.FRAME_INCONSISTENT',
    'source_unavailable': 'CAPTURE.SOURCE_UNAVAILABLE',
    'not_collected': 'CAPTURE.NOT_COLLECTED',
    'detail_read_failed': 'CAPTURE.DETAIL_READ_FAILED',
    'source_stopped': 'CAPTURE.SOURCE_STOPPED',
    'unsupported_layout': 'CONTRACT.UNSUPPORTED_BY_SOURCE',
    'unsupported_in_source': 'CONTRACT.UNSUPPORTED_BY_SOURCE',
    'not_provided': 'DATA.NOT_PROVIDED',
    'pc_waiting_battle': 'CAPTURE.NOT_IN_MATCH',
    'pc_authorizing': 'CAPTURE.PC_AUTH_REQUIRED',
    'pc_needs_authorization': 'CAPTURE.PC_AUTH_REQUIRED',
    'pc_authorization_cancelled': 'CAPTURE.PC_AUTH_CANCELLED',
    'pc_authorization_timeout': 'CAPTURE.PC_AUTH_TIMEOUT',
    'pc_authorization_ipc_failed': 'CAPTURE.PC_AUTH_IPC_FAILED',
    'pc_platform_unsupported': 'CAPTURE.PC_PLATFORM_UNSUPPORTED',
    'pc_read_failed': 'CAPTURE.READ_FAILED',
    'pc_frame_inconsistent': 'CAPTURE.FRAME_INCONSISTENT',
    'pc_unsupported_layout': 'DATA.OFFSETS_MISMATCH',
    'pc_field_unverified': 'CAPTURE.SOURCE_UNAVAILABLE',
}


def spec_for(code: str) -> ErrorSpec:
    try:
        return BY_CODE[code]
    except KeyError:
        raise KeyError(f'error code not registered: {code}') from None


def code_for_reason(reason: str | None) -> str | None:
    """Map a legacy ``reason`` value to its catalog code."""
    if not reason:
        return None
    return LEGACY_REASONS.get(reason)
