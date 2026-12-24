import fcntl
import io
import shlex
from contextlib import redirect_stderr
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
                self.assertEqual(relogin.run('example', ['orders']), 1)
                ssh.assert_called_once()

    def test_no_background_entry_or_empty_run(self):
        with patch('subprocess.run') as ssh, redirect_stderr(io.StringIO()):
            for args in [['run', 'example'], ['run', 'example', 'auth-login'],
                         ['run', 'example', 'orders', '--env-file', 'alt'], ['run', '-bad', 'orders']]:
                with self.assertRaises(SystemExit):
                    relogin.main(args)
            ssh.assert_not_called()

    def test_valid_session_runs_once_and_preserves_arguments(self):
        command = ['--group', 'group A', 'list', '--query', "a'; echo nope"]
        with patch.object(relogin, 'probe', return_value=0), patch('subprocess.run') as ssh:
            ssh.return_value.returncode = 0
            self.assertEqual(relogin.main(['run', 'example', *command]), 0)
            ssh.assert_called_once()
            self.assertEqual(shlex.split(ssh.call_args.args[0][-1])[-len(command):], command)

    def test_login_before_business_and_no_replay_on_failure(self):
        with patch.object(relogin, 'probe', return_value=2), patch('subprocess.run') as call:
            call.side_effect = [subprocess.CompletedProcess([], code) for code in (0, 2)]
            self.assertEqual(relogin.run('example', ['catalog-apply', 'plan.json']), 2)
            self.assertEqual(call.call_count, 2)
            self.assertEqual(call.call_args_list[0].args[0][2:], [
                '--no-env-file', 'auth-login', '--wechat-desktop', '--remote', 'example',
                '--timeout', '360'])
            self.assertTrue(call.call_args.args[0][-1].endswith('catalog-apply plan.json'))

    def test_cancelled_login_stops_business(self):
        with patch.object(relogin, 'probe', return_value=2), patch('subprocess.run') as login:
            login.return_value.returncode = 1
            self.assertEqual(relogin.run('example', ['apply', 'plan.json']), 2)
            login.assert_called_once()

    def test_concurrent_run_stops_before_business(self):
        with self.stamp.open('a') as lock, patch('subprocess.run') as call:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(relogin.run('example', ['orders']), 1)
            call.assert_not_called()

    def test_remove_legacy_schedule(self):
        plist = self.stamp.parent / (relogin.LABEL + '.plist')
        plist.touch()
        with patch.object(relogin, 'AGENTS', self.stamp.parent), patch('subprocess.run') as call:
            call.return_value.returncode = 0
            self.assertEqual(relogin.main(['uninstall']), 0)
            self.assertEqual(call.call_args.args[0][:2], ['launchctl', 'bootout'])
            self.assertFalse(plist.exists())

    def test_listener_accepts_only_fixed_request_and_does_not_poll(self):
        from unittest.mock import MagicMock
        for message, expected in [(b'LOGIN\n', b'OK\n'), (b'run arbitrary command\n', b'')]:
            ssh = MagicMock()
            ssh.stdout = io.BytesIO(b'READY\n' + message)
            ssh.stdin = io.BytesIO()
            with patch('subprocess.Popen') as process, patch('relogin.probe') as probe, \
                    patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0)) as login:
                process.return_value.__enter__.return_value = ssh
                relogin.listen('example')
                self.assertEqual(ssh.stdin.getvalue(), expected)
                self.assertEqual(login.call_count, int(bool(expected)))
                probe.assert_not_called()
