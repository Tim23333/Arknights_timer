from shlex import split
from subprocess import TimeoutExpired
from unittest.mock import Mock

import pytest

from core.emulator.enemy_health.memcore import MemCore


@pytest.mark.parametrize('case', ('match', 'different_hash', 'reused_pid', 'no_mapping', 'deleted', 'timeout'))
def test_apk_proof_uses_the_bound_process_mapping_and_birth(case):
    mc = MemCore.__new__(MemCore)
    mc.adb_serial = '127.0.0.1:16384'
    mc.pid = 42
    mc.package = 'com.hypergryph.arknights'
    boot_id = '4f2e1c71-9322-407b-940c-4d8cb0a88da3'
    mc.process_instance = (boot_id, 101)
    apk = '/data/app/~~random/' + mc.package + '-random/base.apk'
    if case == 'deleted':
        apk += ' (deleted)'
    mc.regions = [] if case == 'no_mapping' else [(0x1000, 0x2000, 'r--p', apk)]
    digest = 'a' * 64
    observed = 'b' * 64 if case == 'different_hash' else digest
    ticks = 102 if case == 'reused_pid' else 101
    process_stat = '42 (main) S ' + '0 ' * 18 + str(ticks)
    checksum = f'{observed}  /proc/42/root{apk}\n'
    if case == 'timeout':
        checksum = TimeoutExpired('sha256sum', 10)
    mc.shell = Mock(side_effect=[checksum, boot_id + '\n' + process_stat])

    assert mc.process_apk_matches(digest) is (case == 'match')
    if case in ('no_mapping', 'deleted'):
        mc.shell.assert_not_called()
    else:
        assert split(mc.shell.call_args_list[0].args[0]) == ['sha256sum', f'/proc/42/root{apk}']
