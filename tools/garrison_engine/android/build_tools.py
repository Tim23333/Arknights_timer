"""构建设备端抓包工具（随包分发，终端用户无需安装任何东西）。

产物写入 ``tools/garrison_engine/android/bin/``，打包时由
``backend/build_exe.py::_bundle_android_tools`` 自动收进 EXE；运行时协议采集会
把它 push 到设备 ``/data/local/.timeline-garrison/`` 并 chmod 755。

用法::

    python tools/garrison_engine/android/build_tools.py            # 只构建内置抓包器
    python tools/garrison_engine/android/build_tools.py --all       # 同时整理 tcpdump
    python tools/garrison_engine/android/build_tools.py --check     # 只检查，不构建

tcpdump（A 方案的包内二进制）需要可信的静态产物：把 ``tcpdump-arm64`` /
``tcpdump-x86_64`` 放到 ``tools/garrison_engine/android/prebuilt/`` 即可，
本脚本不会联网下载任何东西。没有放就自动跳过——运行时回退设备自带 tcpdump。
"""
from __future__ import annotations

import argparse
import hashlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
ANDROID = ROOT / "tools" / "garrison_engine" / "android"
BIN = ANDROID / "bin"
PREBUILT = ANDROID / "prebuilt"

# ABI 后缀与 build_exe 的命名一致；运行时按 getprop ro.product.cpu.abi 选择。
TARGETS = (("arm64", "aarch64-linux-musl"), ("x86_64", "x86_64-linux-musl"))
TCPDUMP_NAMES = ("tcpdump-arm64", "tcpdump-x86_64")


def _zig() -> list[str] | None:
    try:
        result = subprocess.run([sys.executable, "-m", "ziglang", "version"],
                                capture_output=True, text=True)
    except OSError:
        return None
    if result.returncode != 0:
        return None
    return [sys.executable, "-m", "ziglang", "cc"]


def build_sniffer(force: bool = False) -> list[Path]:
    source = ANDROID / "private_sniff.c"
    if not source.is_file():
        raise SystemExit(f"缺少源码：{source}")
    zig = _zig()
    if zig is None:
        raise SystemExit("未安装 ziglang（打包环境依赖）：pip install ziglang")
    BIN.mkdir(parents=True, exist_ok=True)
    outputs = []
    for abi, target in TARGETS:
        output = BIN / f"private-sniff-{abi}"
        if (not force and output.is_file() and output.stat().st_size > 0
                and output.stat().st_mtime >= source.stat().st_mtime):
            outputs.append(output)
            continue
        print(f"[build] private-sniff-{abi} <- {source.name} ({target})")
        with tempfile.TemporaryDirectory(dir=BIN) as stage:
            staged = Path(stage) / output.name
            subprocess.run([*zig, "-target", target, "-static", "-O2",
                            "-o", str(staged), str(source)], check=True)
            if not staged.is_file() or staged.stat().st_size == 0:
                raise RuntimeError(f'未生成设备端产物：{output.name}')
            staged.replace(output)
        outputs.append(output)
    return outputs


def collect_tcpdump() -> list[Path]:
    """整理可选的可信 tcpdump 预编译产物（不下载、不构建第三方代码）。"""
    BIN.mkdir(parents=True, exist_ok=True)
    collected = []
    names = [name for name in TCPDUMP_NAMES
             if (PREBUILT / name).is_file() or (BIN / name).is_file()]
    if not names:
        return collected
    manifest = (PREBUILT / 'SHA256SUMS').read_text(encoding='ascii')
    checksums = {name: digest for digest, name in
                 (line.split() for line in manifest.splitlines() if line.strip())}
    for name in names:
        source, target = PREBUILT / name, BIN / name
        expected = checksums.get(name)
        contents = source.read_bytes() if source.is_file() else None
        if contents is not None and hashlib.sha256(contents).hexdigest() != expected:
            raise RuntimeError(f'预置产物校验失败：{name}')
        if not target.is_file() or hashlib.sha256(target.read_bytes()).hexdigest() != expected:
            if contents is None:
                raise RuntimeError(f'待打包产物校验失败：{name}')
            with tempfile.NamedTemporaryFile(dir=BIN, prefix=name + '.', suffix='.tmp', delete=False) as temp:
                staged = Path(temp.name)
            try:
                staged.write_bytes(contents)
                shutil.copymode(source, staged)
                staged.replace(target)
            finally:
                staged.unlink(missing_ok=True)
        collected.append(target)
    return collected


def main() -> int:
    parser = argparse.ArgumentParser(description="构建随包的设备端抓包工具")
    parser.add_argument("--all", action="store_true", help="同时整理 prebuilt/ 下的 tcpdump")
    parser.add_argument("--force", action="store_true", help="忽略时间戳强制重建")
    parser.add_argument("--check", action="store_true", help="只报告现有产物")
    args = parser.parse_args()

    if args.check:
        existing = sorted(p.name for p in BIN.glob("*") if p.is_file()) if BIN.is_dir() else []
        print("现有产物:", ", ".join(existing) or "（无）")
        print("prebuilt tcpdump:", ", ".join(n for n in TCPDUMP_NAMES if (PREBUILT / n).is_file()) or "（无）")
        return 0

    outputs = build_sniffer(force=args.force)
    for path in outputs:
        print(f"[ok] {path.relative_to(ROOT)} ({path.stat().st_size // 1024} KiB)")
    if args.all:
        collected = collect_tcpdump()
        for path in collected:
            print(f"[ok] {path.relative_to(ROOT)} (tcpdump, 已整理)")
        if not collected:
            print("[skip] 未提供 tcpdump 预编译产物：运行时将回退设备自带 tcpdump")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
