import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import auth_config
import catalog
import login_bridge
import pintuanya


class LoginBridgeTest(unittest.TestCase):
    def test_real_socket_shares_one_request_and_stops_on_disconnect(self):
        with tempfile.TemporaryDirectory(dir='/tmp') as tmp:
            path = Path(tmp) / 'bridge'
            code = ('import login_bridge as b,sys; b.DIRECTORY=b.Path(sys.argv[1]); '
                    'sys.exit(b.serve())')
            with patch.object(login_bridge, 'DIRECTORY', path), subprocess.Popen(
                    [sys.executable, '-u', '-c', code, str(path)], stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE) as server:
                try:
                    self.assertEqual(server.stdout.readline(), b'READY\n')
                    self.assertTrue(login_bridge.connected())
                    self.assertEqual(path.stat().st_mode & 0o777, 0o700)
                    with socket.socket(socket.AF_UNIX) as a, socket.socket(socket.AF_UNIX) as b:
                        for peer in (a, b):
                            peer.settimeout(3)
                            peer.connect(str(path / 'request.sock'))
                        self.assertEqual(server.stdout.readline(), b'LOGIN\n')
                        server.stdin.write(b'OK\n')
                        server.stdin.flush()
                        for peer in (a, b):
                            self.assertEqual(peer.recv(8), b'OK\n')
                    server.stdin.close()
                    server.wait(timeout=3)
                    self.assertFalse(login_bridge.connected())
                finally:
                    server.kill()

    def test_refresh_loads_pair_and_clears_old_cookie_jar(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = auth_config.AuthConfig(Path(tmp)/'.env', {})
            config.save('sid=old', 'old')
            client = pintuanya.Client('sid=old')
            client.cookies = object()
            def finish(*args):
                other = auth_config.AuthConfig(config.path, {})
                other.load()
                other.save('sid=new', 'new')
                return b'OK\n'
            with patch('socket.socket') as sock:
                sock.return_value.__enter__.return_value.recv.side_effect = finish
                self.assertTrue(login_bridge.recover(client, config))
            self.assertEqual((client.cookie, client.device_id, client.cookies), ('sid=new', 'new', None))

    def test_create_then_expired_readback_never_replays_post(self):
        client = pintuanya.Client('sid=test')
        client.recover_login = recover = Mock(return_value=True)
        body = catalog.create_body('g', dict(title='a', category_uuid='new', price='315',
                                             images=['https://example.com/a.png']))
        item = dict(body, goods_uuid='id', is_offline=0)
        empty = {'data': {'list': [], 'total': 0}}
        found = {'data': {'list': [item], 'total': 1}}
        client._request = Mock(side_effect=[empty, empty, {}, pintuanya.LoginError(), found, empty])
        state = {}
        catalog.execute(client, 'g', {'action': 'create', 'body': body}, state, Mock())
        self.assertEqual(state['status'], 'done')
        self.assertEqual([c.args[0] for c in client._request.call_args_list],
                         ['GET', 'GET', 'POST', 'GET', 'GET', 'GET'])
        recover.assert_called_once()

    def test_failed_write_or_cancelled_authorization_never_retries(self):
        for method, ok in [('POST', True), ('PUT', True), ('GET', False)]:
            client = pintuanya.Client('sid=test')
            client._request = Mock(side_effect=pintuanya.LoginError())
            client.recover_login = Mock(return_value=ok)
            with self.assertRaises(pintuanya.LoginError):
                client.request(method, '/example')
            client._request.assert_called_once()

    def test_no_recursion_for_rejected_refresh(self):
        client = pintuanya.Client('sid=test')
        client._request = Mock(side_effect=pintuanya.LoginError())
        client.recover_login = recover = Mock(return_value=True)
        with self.assertRaises(pintuanya.LoginError):
            client.check()
        recover.assert_called_once()
        self.assertEqual(client._request.call_count, 2)
