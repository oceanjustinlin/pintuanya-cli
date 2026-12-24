import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from unittest.mock import patch

import auth_config
import desktop_login
import login_receiver
import pintuanya


class DesktopLoginTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / '.env'
        self.original = 'PINTUANYA_COOKIE=sid=old\nPINTUANYA_DEVICE_ID=old\nOTHER=keep\n'
        self.path.write_text(self.original)
        self.output = io.StringIO()
        for manager in (patch.dict(os.environ, {}, clear=True), redirect_stdout(self.output),
                        redirect_stderr(self.output)):
            manager.__enter__()
            self.addCleanup(manager.__exit__, None, None, None)
        self.args = ['--env-file', str(self.path), 'auth-login', '--wechat-desktop', '--remote', 'example']
        self.data = dict(cookie='sid=fresh', device='fresh-device', no_report=False, no_hooks=False)

    def test_callback(self):
        valid = 'https://www.pintuanya.com/auth?code=x&state=y'
        self.assertTrue(desktop_login.is_callback(valid, 'y'))
        for url in [valid.replace('www.', 'other.'), valid.replace('https:', 'http:'),
                    valid + '&state=y', valid.replace('=y', '=z'), valid.replace('=x', '=')]:
            self.assertFalse(desktop_login.is_callback(url, 'y'))

    def test_sync_only_stdin_and_remote_hooks(self):
        with patch('desktop_login.browser_pair', return_value=('sid=fresh', 'fresh-device')), \
                patch.object(pintuanya.Client, 'check'), patch('login_receiver.after_login') as hooks, \
                patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0, b'PTY_SYNC_VERIFIED\n')) as ssh:
            self.assertEqual(pintuanya.cli(self.args), 0)
        hooks.assert_not_called()
        self.assertEqual(self.path.read_text(), self.original)
        self.assertEqual(json.loads(ssh.call_args.kwargs['input']), self.data)
        for key in ('cookie', 'device'):
            self.assertNotIn(self.data[key], str(ssh.call_args.args) + self.output.getvalue())
        self.assertIn('StrictHostKeyChecking=yes', ssh.call_args.args[0])

    def test_reject_bad_options_before_browser(self):
        with patch('desktop_login.browser_pair') as browser:
            for args in [self.args[:-2], self.args[:-1]+['-oProxyCommand=x'], self.args+['--qr-output','x'],
                         self.args+['--timeout','0'], self.args[:3]+['--remote','example']]:
                self.assertEqual(pintuanya.cli(args), 1)
            browser.assert_not_called()

    def test_failed_local_check_never_syncs(self):
        with patch('desktop_login.browser_pair', return_value=('sid=fresh','fresh-device')), \
                patch.object(pintuanya.Client, 'check', side_effect=pintuanya.LoginError('expired')), \
                patch('desktop_login.send_pair') as send:
            self.assertEqual(pintuanya.cli(self.args), 2)
            send.assert_not_called()

    def receive(self):
        with patch('auth_config.AuthConfig', return_value=auth_config.AuthConfig(self.path)):
            return login_receiver.receive(io.StringIO(json.dumps(self.data)))

    def test_server_rejected_before_save(self):
        with patch.object(pintuanya.Client, 'check', side_effect=pintuanya.LoginError('expired')), \
                patch('login_receiver.after_login') as hooks:
            self.assertEqual(self.receive(), 'DENIED')
            hooks.assert_not_called()
            self.assertEqual(self.path.read_text(), self.original)

    def test_remote_readback_before_hooks(self):
        with patch.object(pintuanya.Client, 'check'), patch('subprocess.run') as child, \
                patch('login_receiver.after_login') as hooks:
            child.return_value.returncode = 1
            self.assertEqual(self.receive(), 'READBACK_FAILED')
            hooks.assert_not_called()
            self.assertFalse(set(auth_config.CREDENTIALS) & child.call_args.kwargs['env'].keys())
            self.assertEqual(child.call_args.args[0][-1], 'check')
            self.assertIn('sid=fresh', self.path.read_text())
            self.assertIn('OTHER=keep', self.path.read_text())
            child.return_value.returncode = 0
            self.data['no_hooks'] = True
            self.assertEqual(self.receive(), 'VERIFIED')
            hooks.assert_not_called()
            self.data.update(no_hooks=False, no_report=True)
            self.assertEqual(self.receive(), 'VERIFIED')
            self.assertTrue(hooks.call_args.args[1])

    def test_ssh_failure_redacted_and_not_retried(self):
        with patch('subprocess.run', return_value=subprocess.CompletedProcess([], 255, b'secret', b'secret')) as ssh:
            with self.assertRaisesRegex(ValueError, '回查') as error:
                desktop_login.send_pair('example', 'sid=fresh', 'device', False, False, 30)
            self.assertNotIn('secret', str(error.exception))
            ssh.assert_called_once()
