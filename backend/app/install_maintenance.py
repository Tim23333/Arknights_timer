"""Offline, same-user installation maintenance. No game or GUI is started."""
from __future__ import annotations

import argparse
from contextlib import ExitStack
from configparser import ConfigParser, Error as IniError
import os
from pathlib import Path
import shutil
import stat
import sys
from uuid import uuid4

from .resource_control.lifecycle import DataRootBusy, DataRootOwner
from .storage.install_ownership import (
    ALL_STORES, LOCATION, MANAGED, PROFILE, check_shared_readonly, check_tree,
    data_chain, directory_field, identifier, local_directory, ordinary, read_record, write_record,
)
from .storage.preference_migration import migrate_legacy_preferences

LEGACY_FILES = ('custom_options.json', 'enemy_adb_config.json')
RESET_JOURNAL = 'install-reset.json'
INSTALL_RECEIPT = 'installation.json'
MODES = ('update', 'prepare-reset', 'reset', 'uninstall-data')
PRODUCT_ID = '72071201-7851-4EE4-964B-CB19BAEA997F'


def _members(root: Path, install: Path, default: Path, *, uninstall: bool = False) -> tuple[str, ...]:
    if root == install:
        return () if uninstall else LEGACY_FILES
    return tuple(name for name in (ALL_STORES if uninstall else MANAGED) if root == default or name != PROFILE)


def _check_member(path: Path, directory: bool) -> bool:
    if not ordinary(path, directory=directory):
        return False
    if directory:
        check_tree(path)
    else:
        check_shared_readonly(path)
    return True


def _lock_root(ownership: ExitStack, root: Path) -> None:
    lock = root / '.breeze-data-owner.lock'
    if ordinary(lock, directory=False) and lock.lstat().st_nlink != 1:
        raise ValueError(f'数据目录拥有者锁存在其他硬链接：{lock}')
    ownership.enter_context(DataRootOwner(root))


def _check_stage(root: Path, stage: Path, allowed: tuple[str, ...], install: Path) -> bool:
    if not ordinary(stage, directory=True):
        return False
    for child in stage.iterdir():
        if child.name not in allowed:
            raise ValueError(f'维护暂存目录含未登记项目：{child}')
        _check_member(child, root != install)
    return True


def _remove_readonly(action, name: str, error: BaseException) -> None:
    # Windows also returns access denied for an imported read-only asset. Only
    # clear the attribute on an exclusive, ordinary entry that we already own.
    path = Path(name)
    entry = path.lstat()
    if (os.name != 'nt' or not isinstance(error, PermissionError)
            or action not in (os.unlink, os.rmdir) or
            not getattr(entry, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_READONLY):
        raise error
    ordinary(path, directory=action == os.rmdir)
    check_shared_readonly(path)
    path.chmod(entry.st_mode | stat.S_IWRITE)
    action(name)


def _recover(record: dict, journal: Path, roots: tuple[Path, ...], install: Path) -> bool:
    # Only reconstruct paths from validated installation/migration roots; no list
    # of deletion paths from the journal is executed.
    token = identifier(record.get('id'))
    phase = record.get('phase')
    uninstall = record.get('uninstall', False)
    if (record.get('install') != str(install) or record.get('current') != str(roots[0])
            or phase not in ('staging', 'committed') or type(uninstall) is not bool):
        raise ValueError(f'安装维护恢复记录与当前数据目录不匹配：{journal}')
    stages = []
    for root in (*roots, install):
        stage = root / ('.breeze-reset-' + token)
        if _check_stage(root, stage, _members(root, install, roots[-1], uninstall=uninstall), install):
            stages.append(stage)
    if phase == 'staging':
        for stage in stages:
            for child in stage.iterdir():
                if os.path.lexists(stage.parent / child.name):
                    raise ValueError(f'恢复旧数据时目标已存在：{stage.parent / child.name}')
        for stage in stages:
            for child in stage.iterdir():
                child.rename(stage.parent / child.name)
            stage.rmdir()
    else:
        for stage in stages:
            shutil.rmtree(stage, onexc=_remove_readonly)
        write_record(journal.with_name(LOCATION), {'schema': 1, 'current': str(roots[0])})
        write_record(journal.with_name(INSTALL_RECEIPT), {'schema': 1, 'install': str(install)})
    journal.unlink()
    return phase == 'committed'


def _reset(roots: tuple[Path, ...], install: Path, journal: Path, *,
           preflight: bool = False, uninstall: bool = False) -> None:
    token = str(uuid4())
    moves = []
    for root in (*roots, install):
        stage = root / ('.breeze-reset-' + token)
        if os.path.lexists(stage):
            raise FileExistsError(stage)
        for name in _members(root, install, roots[-1], uninstall=uninstall):
            source = root / name
            if _check_member(source, root != install):
                moves.append((source, stage))
    if preflight:
        return
    record = {'schema': 1, 'id': token, 'phase': 'staging',
              'install': str(install), 'current': str(roots[0])}
    if uninstall:
        record['uninstall'] = True
    write_record(journal, record)
    try:
        for source, stage in moves:
            stage.mkdir(exist_ok=True)
            source.rename(stage / source.name)
        # All renames stay on their own volume. Publication requires no second
        # copy of reports/media, and a locked item rolls back all earlier moves.
        committed = {**record, 'phase': 'committed'}
        write_record(journal, committed)
    except OSError:
        _recover(record, journal, roots, install)
        raise
    _recover(committed, journal, roots, install)


def maintain(mode: str, install: Path, bootstrap: Path, *, legacy: bool = False) -> None:
    if mode not in MODES:
        raise ValueError('未知安装维护方式')
    install = local_directory(install)
    bootstrap = local_directory(bootstrap)
    default = local_directory(install / 'data')
    if not install.is_dir() or default.is_relative_to(bootstrap) or bootstrap.is_relative_to(install):
        raise ValueError('用户定位目录必须独立于程序安装目录')
    location = bootstrap / LOCATION
    journal = bootstrap / RESET_JOURNAL
    with ExitStack() as ownership:
        _lock_root(ownership, bootstrap)
        receipt = bootstrap / INSTALL_RECEIPT
        complete = ordinary(receipt, directory=False)
        previous = read_record(receipt) if complete else {}
        if mode == 'uninstall-data' and not complete:
            raise ValueError('无法核对卸载的数据归属，请恢复安装登记')
        if complete and directory_field(previous, 'install') != install:
            raise ValueError('当前用户的工具包数据属于另一个安装目录')
        installed = ordinary(location, directory=False)
        if complete and not installed:
            raise ValueError('已安装的数据定位文件缺失，请恢复原定位文件')
        if installed:
            state = read_record(location)
        elif legacy and ordinary(default / PROFILE, directory=True) and ordinary(
                default / PROFILE / LOCATION, directory=False):
            state = read_record(default / PROFILE / LOCATION)
        else:
            unclaimed = default.is_dir() and any(p.name != '.breeze-data-owner.lock' for p in default.iterdir())
            if not legacy and not complete and (mode != 'update' or unclaimed):
                raise ValueError('目标含有尚未核验归属的旧数据，请使用原安装目录')
            state = {'schema': 1, 'current': str(default)}
        roots = data_chain(default, state)
        if state.get('pending') is not None:
            parent = directory_field(state, 'pending')
            if parent.is_relative_to(install) or parent.is_relative_to(bootstrap):
                raise ValueError('待迁移数据目录与程序目录或定位目录重叠')
            if state.get('migrationId') is not None:
                identifier(state['migrationId'])
        if any(root.is_relative_to(bootstrap) or bootstrap.is_relative_to(root) for root in roots):
            raise ValueError('用户定位目录不能嵌套在数据目录中')
        for root in roots[:-1]:
            if root.is_relative_to(install) or install.is_relative_to(root):
                raise ValueError('外置数据目录与程序目录相互嵌套')
        # Lock the same roots the Electron sidecar and migration verifier use.
        for root in sorted(roots):
            _lock_root(ownership, root)
        if ordinary(journal, directory=False):
            if _recover(read_record(journal), journal, roots, install) and mode != 'uninstall-data':
                return
        if mode == 'update':
            needs_import = previous.get('legacyPreferencesPending') is True
            if legacy and not complete or needs_import:
                migrate_legacy_preferences(install, roots[0], native=True)
            if not installed:
                write_record(location, state)
            if not complete or needs_import:
                write_record(receipt, {'schema': 1, 'install': str(install)})
            return
        if state.get('pending') is not None:
            raise ValueError('存在待完成的数据目录迁移，请先完成迁移再清理数据')
        # Save the independent pointer before detaching the old Chromium profile.
        if not installed:
            write_record(location, state)
        _reset(roots, install, journal, preflight=mode == 'prepare-reset', uninstall=mode == 'uninstall-data')
        if mode == 'prepare-reset' and legacy and not complete:
            # If Setup is interrupted before publication, a subsequent update
            # must still be able to import the original HKCU/JSON preferences.
            write_record(receipt, {'schema': 1, 'install': str(install), 'legacyPreferencesPending': True})


def _published_marker(install: Path) -> bool:
    marker = install / 'app' / 'breeze-installed.ini'
    if not ordinary(marker, directory=False):
        return False
    with marker.open('rb') as stream:
        raw = stream.read(4097)
    if len(raw) > 4096:
        return False
    ini = ConfigParser(interpolation=None)
    try:
        ini.read_string(raw.decode('utf-16' if raw.startswith((b'\xff\xfe', b'\xfe\xff')) else 'utf-8-sig'))
    except (UnicodeError, IniError):
        return False
    return ini.get('Install', 'ProductId', fallback='').upper() == PRODUCT_ID and ini.get(
        'Install', 'Layout', fallback='') == '1'


def _registered_root(install: Path) -> bool:
    import winreg
    key = rf'Software\Microsoft\Windows\CurrentVersion\Uninstall\{{{PRODUCT_ID}}}_is1'
    try:
        entry = winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY)
    except FileNotFoundError:
        return False
    with entry as reg:
        for name in ('InstallLocation', 'Inno Setup: App Path'):
            try:
                raw, kind = winreg.QueryValueEx(reg, name)
            except FileNotFoundError:
                continue
            return kind == winreg.REG_SZ and local_directory(raw) == install
    return False


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description='微风的工具包安装维护')
    parser.add_argument('mode', choices=MODES)
    parser.add_argument('--install-root', type=Path, required=True)
    parser.add_argument('--legacy', action='store_true')
    args = parser.parse_args(argv)
    try:
        if not getattr(sys, 'frozen', False):
            raise ValueError('安装维护入口仅用于正式安装包')
        install = local_directory(args.install_root)
        expected = local_directory(install / 'app' / 'resources' / 'backend') / 'breeze-backend.exe'
        if not ordinary(expected, directory=False) or expected != Path(sys.executable):
            raise ValueError('安装目录与正在运行的后台程序不匹配')
        if (args.legacy or args.mode in ('reset', 'uninstall-data')) and not _registered_root(install):
            raise ValueError('安装登记与本次维护目录不匹配')
        if args.legacy and not (ordinary(install / '微风的工具包.exe', directory=False)
                               and ordinary(local_directory(install / 'resources' / 'backend')
                                            / 'breeze-backend.exe', directory=False)):
            raise ValueError('旧版安装与程序文件不匹配')
        if args.mode in ('reset', 'uninstall-data') and not _published_marker(install):
            raise ValueError('新版布局尚未发布，无法提交数据清理')
        base = os.environ.get('LOCALAPPDATA', '')
        maintain(args.mode, args.install_root, local_directory(base) / 'BreezeToolkit' / 'bootstrap',
                 legacy=args.legacy)
    except (ValueError, OSError, DataRootBusy) as error:
        print(f'安装维护失败（{args.mode}）：{error}', file=sys.stderr)
        if isinstance(error, DataRootBusy):
            return 3
        return 4 if isinstance(error, OSError) else 2
    return 0
