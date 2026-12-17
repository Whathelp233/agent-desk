"""macOS memory reporting, tested only with command doubles."""
from contextlib import redirect_stdout
import json
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from desk import cli, gpu


def completed(stdout='', returncode=0):
    return subprocess.CompletedProcess([], returncode, stdout=stdout, stderr='')


class MacMemoryTests(unittest.TestCase):
    def mock_mac_commands(self, pressure='System-wide memory free percentage: 63%\n',
                          total='17179869184\n'):
        return patch.object(gpu.subprocess, 'run', side_effect=[
            completed(total), completed(pressure)])

    def test_snapshot_parses_native_system_memory_commands(self):
        with patch.object(gpu.sys, 'platform', 'darwin'), \
                patch.object(gpu.shutil, 'which', return_value=None), \
                self.mock_mac_commands() as run:
            result = gpu.snapshot()

        self.assertEqual(result, {
            'type': 'system_memory',
            'total_bytes': 17179869184,
            'total_mib': 16384,
            'system_free_percent': 63,
            'source': 'sysctl -n hw.memsize + memory_pressure -Q',
            'dedicated_vram': False,
        })
        self.assertEqual(run.call_args_list[0].args[0],
                         ['sysctl', '-n', 'hw.memsize'])
        self.assertEqual(run.call_args_list[1].args[0],
                         ['memory_pressure', '-Q'])
        self.assertTrue(all(call.kwargs['timeout'] == 5 for call in run.call_args_list))

    def test_json_and_human_output_are_explicit_about_vram(self):
        with patch.object(gpu.sys, 'platform', 'darwin'), \
                patch.object(gpu.shutil, 'which', return_value=None), \
                self.mock_mac_commands():
            output = io.StringIO()
            with patch.object(gpu.sys, 'argv', ['desk', 'gpu', '--json']), \
                    redirect_stdout(output):
                cli.main()
            data = json.loads(output.getvalue())
            self.assertEqual(data['type'], 'system_memory')
            self.assertEqual(data['system_free_percent'], 63)
            self.assertIs(data['dedicated_vram'], False)
            self.assertNotIn('free_mib', data)

        with patch.object(gpu.sys, 'platform', 'darwin'), \
                patch.object(gpu.shutil, 'which', return_value=None), \
                self.mock_mac_commands():
            output = io.StringIO()
            with redirect_stdout(output):
                gpu.show(False)
        self.assertIn('系统内存 16384 MiB', output.getvalue())
        self.assertIn('系统级内存可用比例 63%', output.getvalue())
        self.assertIn('这不是独立显存', output.getvalue())

    def test_native_mac_gate_is_rejected_with_guidance(self):
        args = SimpleNamespace(command='accept', gpu_free_mib=2048,
                               gpu_wait=0, lock=[])
        with patch.object(gpu.sys, 'platform', 'darwin'), \
                patch.object(gpu.shutil, 'which', return_value=None):
            with self.assertRaisesRegex(ValueError, '移除 --gpu-free-mib'):
                gpu.configure(args)
        self.assertEqual(args.lock, [])

    def test_nvidia_smi_on_mac_keeps_existing_gpu_semantics(self):
        with tempfile.TemporaryDirectory() as tmp:
            stub = Path(tmp) / 'nvidia-smi'
            stub.write_text(f'#!{sys.executable}\nprint("0, 1024, 4096")\n')
            stub.chmod(0o700)
            args = SimpleNamespace(command='accept', gpu_free_mib=512,
                                   gpu_wait=0, lock=[])
            with patch.object(gpu.sys, 'platform', 'darwin'), \
                    patch.dict(os.environ, {'PATH': tmp}):
                self.assertEqual(gpu.snapshot(), [
                    {'index': 0, 'free_mib': 1024, 'total_mib': 4096}])
                gpu.configure(args)
            self.assertEqual(args.lock, ['gpu'])

    def test_native_command_errors_are_reported(self):
        with patch.object(gpu.sys, 'platform', 'darwin'), \
                patch.object(gpu.shutil, 'which', return_value=None), \
                patch.object(gpu.subprocess, 'run', return_value=completed(returncode=1)):
            with self.assertRaisesRegex(ValueError, 'sysctl hw.memsize 查询失败'):
                gpu.snapshot()

        with patch.object(gpu.sys, 'platform', 'darwin'), \
                patch.object(gpu.shutil, 'which', return_value=None), \
                patch.object(gpu.subprocess, 'run', side_effect=[
                    completed('17179869184\n'), completed(returncode=2)]):
            with self.assertRaisesRegex(ValueError, 'memory_pressure -Q 查询失败'):
                gpu.snapshot()

    def test_native_command_timeouts_are_reported(self):
        with patch.object(gpu.sys, 'platform', 'darwin'), \
                patch.object(gpu.shutil, 'which', return_value=None), \
                patch.object(gpu.subprocess, 'run',
                             side_effect=subprocess.TimeoutExpired('sysctl', 5)):
            with self.assertRaisesRegex(ValueError, 'sysctl hw.memsize'):
                gpu.snapshot()

        with patch.object(gpu.sys, 'platform', 'darwin'), \
                patch.object(gpu.shutil, 'which', return_value=None), \
                patch.object(gpu.subprocess, 'run', side_effect=[
                    completed('17179869184\n'),
                    subprocess.TimeoutExpired('memory_pressure', 5)]):
            with self.assertRaisesRegex(ValueError, 'memory_pressure -Q'):
                gpu.snapshot()

    def test_invalid_native_output_is_rejected(self):
        invalid_cases = [
            ('not bytes\n', 'System-wide memory free percentage: 50%\n'),
            ('17179869184\n', 'No percentage in this output\n'),
            ('17179869184\n', 'System-wide memory free percentage: 101%\n'),
        ]
        for total, pressure in invalid_cases:
            with self.subTest(total=total, pressure=pressure), \
                    patch.object(gpu.sys, 'platform', 'darwin'), \
                    patch.object(gpu.shutil, 'which', return_value=None), \
                    self.mock_mac_commands(pressure=pressure, total=total):
                with self.assertRaises(ValueError):
                    gpu.snapshot()


if __name__ == '__main__':
    unittest.main()
