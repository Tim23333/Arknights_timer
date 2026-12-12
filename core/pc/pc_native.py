"""Diagnostic read of the Windows Arknights client using only Win32 memory APIs."""

import argparse
import sys

from core.pc.pc_memory import WindowsProcessMemory, query_process_image

from core.emulator.timer.process_scan import list_processes


_PC_IMAGE = 'Arknights.exe'


def main(argv=None):
    parser = argparse.ArgumentParser(description='验证 Windows PC 客户端的只读内存访问')
    parser.add_argument('--pid', type=int, help='有多个客户端实例时明确指定 PID')
    args = parser.parse_args(argv)
    pid = args.pid
    if pid is None:
        matches = [pid for name, pid, _ in list_processes() if name.casefold() == _PC_IMAGE.casefold()]
        if len(matches) != 1:
            parser.error(f'找到 {len(matches)} 个 {_PC_IMAGE}，请启动客户端或用 --pid 指定实例')
        pid = matches[0]

    step = '查询进程映像'
    try:
        image = query_process_image(pid)
        if image.name.casefold() != _PC_IMAGE.casefold():
            raise OSError(f'目标映像不是 {_PC_IMAGE}：{image}')
        print(f'已识别 PC 客户端 PID {pid} · {image}', flush=True)
        step = '申请只读进程句柄并核对架构'
        with WindowsProcessMemory.open(pid, expected_image=image) as memory:
            step = '核对映像并读取主模块文件头'
            if memory.read(memory.image_base(), 2) != b'MZ':
                raise OSError('主模块文件头签名不匹配')
    except (OSError, ValueError) as error:
        print(f'{step}失败：{error}', file=sys.stderr)
        return 1

    print('Win32 ReadProcessMemory 已读取并验证主模块文件头。')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
