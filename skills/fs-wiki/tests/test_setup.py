"""安装脚本的退出状态与凭据提示。"""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]

class SetupTests(unittest.TestCase):
    def run_setup(self, code):
        with tempfile.TemporaryDirectory() as directory:
            python = Path(directory)/'python3'
            python.write_text('#!/bin/sh\nexit ' + str(code) + '\n')
            python.chmod(0o700)
            return subprocess.run(['/bin/bash', str(ROOT/'setup.sh')], env={**os.environ, 'PATH':directory + ':/usr/bin:/bin', 'LARK_APP_ID':'fake', 'LARK_APP_SECRET':'fake'}, capture_output=True, text=True)

    def test_install_failure_is_nonzero(self):
        self.assertNotEqual(self.run_setup(9).returncode, 0)

    def test_environment_credentials_do_not_require_env_file(self):
        result = self.run_setup(0)
        self.assertEqual(result.returncode, 0)
        self.assertNotIn('缺少', result.stdout + result.stderr)
