#!/usr/bin/env python3
"""Build the Windows sidecar used by the Electron application.

The sidecar owns capture, protocols, user storage and the explicitly authorized
read-only host helper. Electron packages UI and artwork alongside it.
Run the root npm make command to produce the complete desktop distribution.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from app.version import PRODUCT_NAME, VERSION, VERSION_LABEL, windows_version_tuple


def _compile_device_binary(source: Path, output: Path, target: str) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as stage:
        staged = Path(stage) / output.name
        subprocess.run([sys.executable, "-m", "ziglang", "cc", "-target", target, "-static",
                        "-O2", "-o", str(staged), str(source)], check=True)
        if not staged.is_file() or staged.stat().st_size == 0:
            raise RuntimeError(f'未生成设备端产物：{output.name}')
        staged.replace(output)


def _ensure_memsrv(tools_dir: Path) -> None:
    """memsrv.c 更新或 bin/memsrv 缺失时, 用 ziglang 交叉编译 aarch64 静态二进制。
    memsrv v5 是唯一内存读取后端，因此构建失败必须终止打包。"""
    src = tools_dir.parent / "core" / "emulator" / "enemy_health" / "memsrv.c"
    out = tools_dir.parent / "core" / "emulator" / "enemy_health" / "bin" / "memsrv"
    if not src.is_file():
        raise RuntimeError('未找到 memsrv.c，无法构建唯一受支持的 memsrv v5 后端')
    if out.is_file() and out.stat().st_size > 0 and out.stat().st_mtime >= src.stat().st_mtime:
        print(f"[INFO] memsrv 已是最新: {out}")
        return
    print("[INFO] 构建 memsrv (zig cc -> aarch64-linux-musl 静态)...")
    try:
        _compile_device_binary(src, out, 'aarch64-linux-musl')
    except subprocess.CalledProcessError as error:
        raise RuntimeError(
            'memsrv v5 构建失败（可通过 pip install ziglang 修复）；'
            '未生成唯一受支持的内存读取后端，已终止打包') from error
    print(f"[OK] memsrv 构建完成: {out} ({out.stat().st_size} bytes)")


def _build_garrison_engine(backend_dir: Path, tools_dir: Path) -> Path:
    cargo = shutil.which("cargo")
    if cargo is None:
        raise RuntimeError("构建卫戍引擎需要构建机器安装 Rust 工具链（cargo）")
    target = backend_dir / "build" / "garrison_engine"
    manifest = tools_dir / "garrison_engine" / "Cargo.toml"
    subprocess.run([cargo, "build", "--offline", "--locked", "--release",
                    "--manifest-path", str(manifest), "--target-dir", str(target)], check=True)
    executable = target / "release" / ("timeline-garrison.exe" if os.name == "nt" else "timeline-garrison")
    if not executable.is_file():
        raise RuntimeError("卫戍引擎构建完成，找不到运行文件")
    return executable


def _build_pc_native_batch(backend_dir: Path, tool_dir: Path) -> Path:
    cargo = shutil.which("cargo")
    if cargo is None:
        raise RuntimeError("构建 PC 批量读取模块需要 Rust 工具链（cargo）")
    target = backend_dir / "build" / "pc_native_batch"
    subprocess.run([cargo, "build", "--offline", "--locked", "--release",
                    "--manifest-path", str(tool_dir / "Cargo.toml"), "--target-dir", str(target)], check=True)
    library = target / "release" / "pc_native_batch.dll"
    if not library.is_file():
        raise RuntimeError("PC 批量读取模块构建后找不到 DLL")
    return library


def _build_garrison_memsrv(backend_dir: Path, tools_dir: Path) -> list[Path]:
    source = tools_dir / "garrison_engine" / "android" / "private_memsrv.c"
    shared = tools_dir.parent / "core" / "emulator" / "enemy_health" / "memsrv.c"
    updated = max(path.stat().st_mtime for path in (source, shared))
    outputs = []
    for name, target in (("arm64", "aarch64-linux-musl"), ("x86_64", "x86_64-linux-musl")):
        output = backend_dir / "build" / "garrison_engine" / f"private-memsrv-{name}"
        if not output.is_file() or output.stat().st_size == 0 or output.stat().st_mtime < updated:
            _compile_device_binary(source, output, target)
        outputs.append(output)
    return outputs


def _build_android_tools(backend_dir: Path) -> None:
    """打包前构建随包的设备端抓包工具，失败即终止（与 memsrv 同策略）。

    干净 checkout 里 ``tools/garrison_engine/android/bin`` 是被忽略的构建产物；
    不在这里构建，发布包就不会带 private-sniff/tcpdump，协议采集在缺 tcpdump
    的模拟器上直接不可用。
    """
    script = backend_dir.parent / "tools" / "garrison_engine" / "android" / "build_tools.py"
    if not script.is_file():
        raise RuntimeError(f"缺少设备端工具构建脚本：{script}")
    print("[INFO] 构建设备端抓包工具 (zig -> private-sniff/tcpdump)...")
    try:
        subprocess.run([sys.executable, str(script), "--all"], cwd=backend_dir.parent, check=True)
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeError("设备端工具构建失败，请检查构建输出与预置文件校验结果。") from error


def _bundle_android_tools(cmd: list[str], backend_dir: Path) -> None:
    """Only ship the four verified runtime targets, even in a reused build directory."""
    folder = backend_dir.parent / "tools" / "garrison_engine" / "android" / "bin"
    assets = [folder / f'{tool}-{abi}' for tool in ('private-sniff', 'tcpdump') for abi in ('arm64', 'x86_64')]
    missing = [path.name for path in assets if not path.is_file() or path.stat().st_size == 0]
    if missing:
        raise RuntimeError('设备端工具缺失或为空，无法打包：' + '、'.join(missing))
    for asset in assets:
        cmd.extend(["--add-data", _add_data_arg(asset, "tools/garrison_engine/android/bin")])


def _add_data_arg(src: Path, dst: str) -> str:
    # PyInstaller 的 --add-data 在 Windows 使用 ';' 分隔，在 Linux/macOS 使用 ':'
    sep = ";" if os.name == "nt" else ":"
    return f"{src}{sep}{dst}"


def stage_global_assets(package_dir: Path) -> tuple[Path, ...]:
    """Ship the new reader's production modules, never fake-memory tests.

    A narrow manifest keeps this addition independent of legacy tools assets.
    Missing modules fail packaging rather than yielding a half-working EXE.
    """
    names = ('__init__.py', 'memory.py', 'optional_memory.py', 'reader.py',
             'engine_clock.py', 'wave_state.py', 'profiling.py', 'blackboard.py', 'counters.py')
    assets = tuple(package_dir / name for name in names)
    if not all(path.is_file() for path in assets):
        raise RuntimeError('关卡全局状态模块不完整，不能继续打包')
    return assets


def stage_timer_assets(package_dir: Path) -> tuple[Path, ...]:
    """Keep the read-only timer APIs without shipping the retired Tk frontend."""
    assets = tuple(package_dir / name for name in (
        '__init__.py', 'ak_memory_reader.py', 'process_scan.py'))
    if not all(path.is_file() for path in assets):
        raise RuntimeError('手动寻址与时钟运行模块不完整，不能继续打包')
    return assets


def _runtime_tool_snapshot(source: Path, build_dir: Path) -> Path:
    """Stage fresh runtime data without local experiments or retired display code."""
    build_dir.mkdir(parents=True, exist_ok=True)
    parent = Path(tempfile.mkdtemp(prefix='runtime-tools-', dir=build_dir))
    snapshot = parent / source.name
    shutil.copytree(source, snapshot, ignore=shutil.ignore_patterns(
        '__pycache__', '.pytest_cache', '*.pyc', '*.pkl', '*_ui.py', 'test_*',
        'parallel_detail.py', 'config.json'))
    return snapshot


def _runtime_bundle_manifest(bundle_dir: Path, backend_dir: Path) -> Path:
    """The embedded subset excludes reference dumps; its manifest must match it."""
    payload = json.loads((bundle_dir / 'manifest.json').read_text(encoding='utf-8'))
    runtime_folders = {'tables', 'catalogs', 'offsets', 'overrides', 'schemas'}
    payload['files'] = {name: info for name, info in payload.get('files', {}).items()
                        if name.split('/')[0] in runtime_folders}
    payload['distribution'] = 'embedded_runtime_subset'
    path = backend_dir / 'build' / 'game_data_manifest' / 'manifest.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return path


def _pyinstaller_env() -> dict:
    """返回隔离外部 ICU 污染的 PyInstaller 子进程环境。

    Qt6Core 在 Windows 上链接系统 ``icuuc.dll``。Codex/文档工具等宿主环境
    可能把自带 Poppler 的 ICU 目录放进 PATH；PyInstaller 的依赖扫描会把那份
    不兼容 ICU 误收进包，导致冻结程序导入 PySide6.QtCore 时出现 WinError 127
    （找不到指定的程序）。构建时移除所有带非系统 icuuc.dll 的 PATH 项，并把
    System32 放在最前，让扫描器识别并排除 Windows 自带 ICU。
    """
    env = os.environ.copy()
    if os.name != "nt":
        return env

    system_root = Path(env.get("SystemRoot", r"C:\Windows"))
    system32 = system_root / "System32"
    system32_key = os.path.normcase(os.path.abspath(str(system32)))
    kept = []
    removed = []
    for raw in env.get("PATH", "").split(os.pathsep):
        if not raw:
            continue
        path_key = os.path.normcase(os.path.abspath(raw))
        if path_key == system32_key:
            continue  # 下方统一只在 PATH 首位放一份 System32
        if path_key != system32_key and (Path(raw) / "icuuc.dll").is_file():
            removed.append(raw)
            continue
        kept.append(raw)
    env["PATH"] = os.pathsep.join([str(system32), *kept])
    if removed:
        print("[INFO] PyInstaller 已隔离外部 ICU PATH: " + ", ".join(removed))
    return env


def _complete_windows_onedir_dependencies(internal: Path) -> None:
    """Recover imports from the active Conda prefix without staging its ICU DLLs."""
    library = Path(sys.base_prefix) / 'Library' / 'bin'
    if os.name != 'nt' or not library.is_dir() or not (Path(sys.base_prefix) / 'conda-meta').is_dir():
        return

    import pefile  # Provided by PyInstaller on Windows.

    windows = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32'
    binaries = [file for file in internal.rglob('*') if file.suffix.lower() in {'.dll', '.pyd'} and file.is_file()]
    present = {file.name.lower() for file in binaries} | {file.name.lower() for file in windows.glob('*.dll')}
    candidates = {file.name.lower(): file for file in library.glob('*.dll')
                  if file.name.lower() not in {'icuuc.dll', 'icuin.dll', 'icudt.dll'}}
    added = []
    import_table = pefile.DIRECTORY_ENTRY['IMAGE_DIRECTORY_ENTRY_IMPORT']
    delay_table = pefile.DIRECTORY_ENTRY['IMAGE_DIRECTORY_ENTRY_DELAY_IMPORT']
    while binaries:
        file = binaries.pop()
        with pefile.PE(str(file), fast_load=True) as image:
            image.parse_data_directories(directories=[import_table, delay_table])
            imports = (*getattr(image, 'DIRECTORY_ENTRY_IMPORT', ()),
                       *getattr(image, 'DIRECTORY_ENTRY_DELAY_IMPORT', ()))
            for entry in imports:
                name = entry.dll.decode('ascii').lower()
                if name in present or name not in candidates:
                    continue
                source = candidates[name]
                target = internal / source.name
                shutil.copy2(source, target)
                binaries.append(target)
                present.add(name)
                added.append(source.name)
    if added:
        print('[INFO] 已补齐冻结后台的 Conda 原生依赖: ' + ', '.join(sorted(added)))


def _frontend_version(repo_root: Path) -> str:
    from app.version import VERSION
    return VERSION.removeprefix("v")


def _ensure_frontend_static(repo_root: Path) -> None:
    """Build the one Electron renderer before producing a distribution."""
    node = shutil.which("node")
    if node is None:
        raise RuntimeError("请安装 Node.js 并在项目根目录执行 npm ci")
    result = subprocess.run([node, str(repo_root / "desktop/scripts/build.mjs")], cwd=repo_root)
    if result.returncode != 0:
        raise RuntimeError("Electron 前端构建失败")




def _write_windows_version_file(backend_dir: Path, executable_name: str) -> Path:
    """生成 PyInstaller 使用的 Windows FileVersion/ProductVersion 资源。"""
    numeric = windows_version_tuple()
    numeric_text = ".".join(str(part) for part in numeric)
    output = backend_dir / "build" / "version_info" / f"{executable_name}.txt"
    output.parent.mkdir(parents=True, exist_ok=True)
    strings = {
        "CompanyName": "Tim23333",
        "FileDescription": f"{PRODUCT_NAME} {VERSION_LABEL}",
        "FileVersion": numeric_text,
        "InternalName": executable_name,
        "OriginalFilename": f"{executable_name}.exe",
        "ProductName": PRODUCT_NAME,
        "ProductVersion": VERSION,
    }
    string_rows = ",\n".join(
        f"StringStruct({key!r}, {value!r})" for key, value in strings.items())
    output.write_text(
        "VSVersionInfo(\n"
        "  ffi=FixedFileInfo(\n"
        f"    filevers={numeric!r}, prodvers={numeric!r},\n"
        "    mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),\n"
        "  kids=[\n"
        "    StringFileInfo([StringTable('040904B0', [\n"
        f"      {string_rows}\n"
        "    ])]),\n"
        "    VarFileInfo([VarStruct('Translation', [1033, 1200])])\n"
        "  ]\n"
        ")\n",
        encoding="utf-8",
    )
    return output


def _build_main_app(backend_dir: Path, repo_root: Path, icon_path: Path, args) -> int:
    """Package the versioned sidecar and its headless authorization helper."""
    entry = backend_dir / "run.py"
    tools_dir = repo_root / "tools"
    data_dir = backend_dir / "data"
    tables_dir = repo_root / "data" / "tables"
    if not entry.is_file():
        print(f"[ERROR] 未找到入口脚本: {entry}")
        return 1

    version_file = _write_windows_version_file(backend_dir, args.name)

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--name",
        args.name,
        "--icon",
        str(icon_path),
        "--version-file",
        str(version_file),
        "--paths",
        str(repo_root),
        "--distpath",
        str(backend_dir / "dist"),
        "--workpath",
        str(backend_dir / "build" / "main"),
        "--specpath",
        str(backend_dir / "build" / "specs"),
    ]

    if args.onedir:
        cmd.append("--onedir")
    else:
        cmd.append("--onefile")

    if args.console:
        cmd.append("--console")
    else:
        cmd.append("--windowed")

    # 打包附加数据
    if icon_path.is_file():
        cmd.extend(["--add-data", _add_data_arg(icon_path, ".")])
    # Preserve existing tool data destinations; the new package has an explicit
    # production manifest so synthetic unit fixtures never enter either EXE.
    core = repo_root / 'core'
    roots = (tools_dir, core / 'emulator', core / 'pc')
    for entry_path in sorted(entry for root in roots for entry in root.iterdir()):
        if entry_path.parent == tools_dir and entry_path.name in {
            'ak_live_rng', 'character_status', 'deploy_tracker', 'enemy_health',
            'speed_scanner', 'stage_global_state', 'timer', 'pc_native_batch'}:
            # An upgraded checkout can retain ignored caches at the old paths.
            continue
        # New labs/maintenance tools are development inputs, not application
        # resources. Exclude the whole subtree, including ignored local caches;
        # preserve legacy runtime destinations and their established contents.
        if entry_path.name in {'capture_lab', 'knowledge', 'performance', 'webui_assets', '__pycache__'}:
            continue
        if entry_path.name.startswith('test_') or entry_path.name in {
            'bench_pc_garrison_self_area.py', 'pc_native.py', 'build_deployment_pack.py', 'build_tomimi_pack.py', 'extract_legacy_builtin.py',
            'verify_builtin_resources.py'}:
            continue
        if entry_path.name == 'garrison_engine':
            garrison_engine = _build_garrison_engine(backend_dir, tools_dir)
            cmd.extend(['--add-binary', _add_data_arg(garrison_engine, 'tools/garrison_engine')])
            for private_memsrv in _build_garrison_memsrv(backend_dir, tools_dir):
                cmd.extend(['--add-data', _add_data_arg(private_memsrv, 'tools/garrison_engine')])
            _build_android_tools(backend_dir)
            _bundle_android_tools(cmd, backend_dir)
        elif entry_path.name == 'pc_native_batch':
            if os.name == 'nt':
                native = _build_pc_native_batch(backend_dir, entry_path)
                cmd.extend(['--add-binary', _add_data_arg(native, 'core/pc')])
        elif entry_path.name == 'stage_global_state':
            for asset in stage_global_assets(entry_path):
                cmd.extend(['--add-data', _add_data_arg(asset, 'core/emulator/stage_global_state')])
        elif entry_path.name == 'timer':
            for asset in stage_timer_assets(entry_path):
                cmd.extend(['--add-data', _add_data_arg(asset, 'core/emulator/timer')])
        elif entry_path.name == 'enemy_health' and entry_path.is_dir():
            # A filtered, unique snapshot keeps the legacy destination without
            # bundling local tests/experiments or exceeding Windows argv limits.
            # Never reuse an old snapshot: excluded files could survive there.
            snapshot = _runtime_tool_snapshot(entry_path, backend_dir / 'build')
            cmd.extend(['--add-data', _add_data_arg(snapshot, 'core/emulator/enemy_health')])
        else:
            destination = (entry_path if entry_path.is_dir() else entry_path.parent).relative_to(repo_root).as_posix()
            asset = (_runtime_tool_snapshot(entry_path, backend_dir / 'build')
                     if entry_path.is_dir() else entry_path)
            cmd.extend(['--add-data', _add_data_arg(asset, destination)])
    if data_dir.is_dir():
        cmd.extend(["--add-data", _add_data_arg(data_dir, "backend/data")])
    # Immutable provider/consumer contract; exclude Python tests and fixtures.
    for filename in ('stage_global.schema.json', 'garrison_evidence.schema.json', 'runtime_storage.json'):
        contract_file = backend_dir / 'app' / 'contracts' / filename
        if contract_file.is_file():
            cmd.extend(['--add-data', _add_data_arg(contract_file, 'backend/app/contracts')])
    # Include the replaceable runtime data bundle without the large reference dumps.
    bundle_dir = repo_root / 'game_data'
    if (bundle_dir / 'manifest.json').is_file():
        runtime_manifest = _runtime_bundle_manifest(bundle_dir, backend_dir)
        cmd.extend(['--add-data', _add_data_arg(runtime_manifest, 'game_data')])
        for name in ('tables', 'catalogs', 'offsets', 'overrides', 'schemas'):
            folder = bundle_dir / name
            if folder.is_dir():
                cmd.extend(['--add-data', _add_data_arg(folder, f'game_data/{name}')])
    # Electron distributes the renderer, core art and plugin art once alongside
    # this sidecar. Their explicit roots are supplied by the launching host.
    beginner_guide = repo_root / "docs" / "新手使用教程.md"
    if beginner_guide.is_file():
        cmd.extend(["--add-data", _add_data_arg(beginner_guide, "docs")])
    # 敌人名称数据库 (core/emulator/enemy_health 运行时按 data/tables 相对路径查找)
    if tables_dir.is_dir():
        for f in tables_dir.glob("enemy_handbook_table*.bin"):
            cmd.extend(["--add-data", _add_data_arg(f, "data/tables")])
        for f in tables_dir.glob("enemy_names*.json"):
            cmd.extend(["--add-data", _add_data_arg(f, "data/tables")])
        # 动作生效帧数据 (ark_parser/extract_effect_frames.py 产物)
        for f in tables_dir.glob("effect_frames.json"):
            cmd.extend(["--add-data", _add_data_arg(f, "data/tables")])
        # 干员名数据库 (core/emulator/deploy_tracker/char_names 按 data/tables 相对路径重建)
        for f in tables_dir.glob("character_table*.bin"):
            cmd.extend(["--add-data", _add_data_arg(f, "data/tables")])
    # 干员名缓存 (deploy_tracker 优先读缓存, ark_parser 相对路径)
    char_names_json = repo_root / "ark_parser" / "char_names.json"
    if char_names_json.is_file():
        cmd.extend(["--add-data", _add_data_arg(char_names_json, "ark_parser")])

    # 常用隐藏导入（避免运行时漏模块）
    cmd.extend(["--hidden-import", "core.emulator.timer.ak_memory_reader"])
    cmd.extend(["--hidden-import", "core.emulator.deploy_tracker.ak_deploy_reader"])
    cmd.extend(["--hidden-import", "core.emulator.enemy_health.enemy_reader"])
    cmd.extend(["--hidden-import", "core.emulator.enemy_health.memcore"])
    cmd.extend(["--hidden-import", "core.emulator.enemy_health.enemy_db"])
    cmd.extend(["--hidden-import", "core.emulator.enemy_health.game_structs"])
    cmd.extend(["--hidden-import", "core.emulator.enemy_health.stage_export"])
    cmd.extend(["--hidden-import", "numpy"])
    cmd.extend(["--hidden-import", "orjson"])
    cmd.extend(["--hidden-import", "pymem"])
    cmd.extend(["--hidden-import", "PySide6.QtCore"])
    cmd.extend(["--hidden-import", "websockets"])   # WS 推送服务 (桌面_app 内延迟导入)

    cmd.append(str(entry))

    print("[INFO] 开始打包主程序...")
    print("[INFO] 命令:\n  " + " ".join(f'"{c}"' if " " in c else c for c in cmd))

    proc = subprocess.run(cmd, cwd=str(backend_dir), env=_pyinstaller_env())
    if proc.returncode != 0:
        print(f"[ERROR] 主程序打包失败，退出码={proc.returncode}")
        return proc.returncode

    out = backend_dir / "dist" / (f"{args.name}.exe" if not args.onedir else args.name)
    if args.onedir:
        _complete_windows_onedir_dependencies(out / '_internal')
    print(f"[OK] 主程序打包完成: {out}")
    return 0




def main() -> int:
    parser = argparse.ArgumentParser(description="Build backend desktop EXE with PyInstaller.")
    parser.add_argument(
        "--name",
        help=f"输出程序名（默认 {PRODUCT_NAME}_{VERSION_LABEL}）")
    parser.add_argument(
        "--icon",
        default=str(Path(__file__).resolve().parent.parent / "resources/images/app/timeline.ico"),
        help="ico 图标路径（默认核心资源 resources/images/app/timeline.ico）",
    )
    parser.add_argument("--onedir", action="store_true", help="使用 onedir 模式（默认 onefile）")
    parser.add_argument("--no-clean", action="store_true", help="不清理 build/dist 临时目录")
    parser.add_argument("--console", action="store_true", help="显示控制台窗口（由 Electron 管理后台控制台）")
    parser.add_argument("--skip-timer", action="store_true", help="兼容旧构建参数，权限助手已整合到后台服务")
    parser.add_argument("--skip-frontend", action="store_true",
                        help="前端由 Electron 构建流程提供，跳过重复构建")
    args = parser.parse_args()
    if not args.name:
        args.name = f"{PRODUCT_NAME}_{VERSION_LABEL}"

    backend_dir = Path(__file__).resolve().parent
    repo_root = backend_dir.parent
    workspace_root = repo_root.parent

    print(f"[INFO] 当前应用版本: {VERSION_LABEL}（修改 backend/app/version.py）")

    icon_path = Path(args.icon).expanduser().resolve()
    if not icon_path.is_file():
        print(f"[ERROR] 未找到 ico 图标: {icon_path}")
        return 1

    tools_dir = repo_root / "tools"
    if not tools_dir.is_dir():
        print(f"[ERROR] 未找到 tools 目录: {tools_dir}")
        return 1
    contract_check = subprocess.run([sys.executable, str(tools_dir / 'generate_storage_contract.py'), '--check'],
                                    cwd=repo_root)
    if contract_check.returncode:
        return contract_check.returncode

    # 可选清理旧目录 (失败多因 exe 正在运行/被占用, 直接报错而不是静默带病打包)
    if not args.no_clean:
        for d in (backend_dir / "build", backend_dir / "dist"):
            if not d.exists():
                continue
            try:
                shutil.rmtree(d)
            except OSError as exc:
                print(f"[ERROR] 无法清理 {d}: {exc}")
                print("        请关闭正在运行的已打包 exe 及占用该目录的程序后重试")
                return 1

    # 步骤 0: 构建 memsrv 设备侧内存服务 (源码更新时)
    print("\n" + "=" * 60)
    print("[步骤 0] 检查 memsrv 设备侧内存服务...")
    print("=" * 60)
    _ensure_memsrv(tools_dir)

    # Build the Electron-owned renderer before sidecar packaging.
    if args.skip_frontend:
        print("\n[INFO] --skip-frontend: 前端由 Electron 构建流程提供")
    else:
        print("\n" + "=" * 60)
        print("[步骤 0.5] 构建前端（排轴工具页面）...")
        print("=" * 60)
        _ensure_frontend_static(repo_root)

    print("\n" + "=" * 60)
    print("[INFO] 打包正式后台服务与无界面权限助手...")
    print("=" * 60)
    ret = _build_main_app(backend_dir, repo_root, icon_path, args)
    if ret != 0:
        return ret

    print("\n" + "=" * 60)
    print("[OK] 打包完成！")
    print(f"[INFO] 后端版本: {VERSION_LABEL} | 前端版本: v{_frontend_version(repo_root)}")
    print(f"[INFO] 输出目录: {backend_dir / 'dist'}")
    print(f"[INFO] 文件列表:")
    dist_dir = backend_dir / "dist"
    if dist_dir.exists():
        for f in dist_dir.iterdir():
            if f.suffix == ".exe":
                size_mb = f.stat().st_size / (1024 * 1024)
                print(f"  - {f.name} ({size_mb:.1f} MB)")
    print("=" * 60)
    print('[TIP] 寻址工具已内嵌到主程序中，点击"打开寻址工具"即可使用。')
    print('[TIP] 敌人监控需要 MuMu 模拟器已启动并 adb root（MuMu 默认支持）。')
    print('[TIP] 若首次运行被拦截，请在 Windows 安全提示中选择"仍要运行"。')
    print(f"[TIP] 当前工作区根目录: {workspace_root}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

