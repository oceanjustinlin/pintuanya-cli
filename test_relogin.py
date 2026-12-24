import fcntl
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import relogin


class ReloginTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        state = patch.object(relogin, 'STATE', Path(tmp.name))
        self.stamp = state.start() / 'example'
        self.addCleanup(state.stop)

    def test_only_explicit_rejection_requests_login(self):
        for code, output, expected in [
            (0, b'PTY_LOGIN_VALID', 0), (2, b'PTY_LOGIN_REJECTED', 2),
            (255, b'PTY_LOGIN_REJECTED', 1), (2, b'', 1), (0, b'', 1),
        ]:
            with patch('subprocess.run', return_value=subprocess.CompletedProcess([], code, output)):
                self.assertEqual(relogin.probe('example'), expected)

    def test_timeout_or_missing_ssh_does_not_prompt(self):
        for error in (subprocess.TimeoutExpired('ssh', 50), OSError()):
            with patch('subprocess.run', side_effect=error) as ssh:
                self.assertEqual(relogin.run('example'), 1)
                ssh.assert_called_once()

    def test_cancelled_prompt_cooldown_and_manual_recovery(self):
        with patch.object(relogin, 'probe', side_effect=[2, 2, 0, 2]), \
                patch('subprocess.run', return_value=subprocess.CompletedProcess([], 1)) as login:
            self.assertEqual(relogin.run('example'), 2)
            self.assertEqual(relogin.run('example'), 2)
            login.assert_called_once()
            self.assertEqual(relogin.run('example'), 0)
            self.assertEqual(relogin.run('example'), 2)
            self.assertEqual(login.call_count, 2)
            self.assertEqual(login.call_args.args[0][2:], [
                '--no-env-file', 'auth-login', '--wechat-desktop', '--remote', 'example',
                '--timeout', '360'])

    def test_retry_after_cooldown_and_clear_stamp(self):
        self.stamp.write_text('pending')
        with patch.object(relogin, 'probe', return_value=2), \
                patch('time.time', return_value=self.stamp.stat().st_mtime + relogin.COOLDOWN), \
                patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0)) as login:
            self.assertEqual(relogin.run('example'), 0)
            login.assert_called_once()
            self.assertEqual(self.stamp.stat().st_size, 0)

    def test_concurrent_run_skips_check(self):
        with self.stamp.open('a') as lock, patch.object(relogin, 'probe') as check:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(relogin.run('example'), 0)
            check.assert_not_called()
