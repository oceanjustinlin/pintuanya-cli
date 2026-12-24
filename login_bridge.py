"""Server end of the outbound Mac SSH session. No credentials cross this channel."""
import fcntl
import os
from pathlib import Path
import select
import socket
import sys
import time

from auth_config import CREDENTIALS

DIRECTORY = Path(__file__).resolve().parent / 'data' / 'login-bridge'
TIMEOUT = 420


def serve():
    DIRECTORY.mkdir(mode=0o700, parents=True, exist_ok=True)
    if DIRECTORY.is_symlink() or DIRECTORY.stat().st_uid != os.getuid():
        return 1
    DIRECTORY.chmod(0o700)
    path = DIRECTORY / 'request.sock'
    with (DIRECTORY / 'listener.lock').open('a') as lock, socket.socket(socket.AF_UNIX) as listener:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 1
        path.unlink(missing_ok=True)
        listener.bind(str(path))
        listener.listen()
        try:
            return relay(listener)
        finally:
            path.unlink(missing_ok=True)


def relay(listener):
    # One interactive authorization serves all concurrent callers.
    pending = []
    deadline = None
    try:
        print('READY', flush=True)
        while True:
            timeout = None if deadline is None else max(0, deadline - time.monotonic())
            ready, _, _ = select.select([listener, sys.stdin], [], [], timeout)
            if not ready:
                return 1
            if listener in ready:
                peer, _ = listener.accept()
                pending.append(peer)
                if deadline is None:
                    deadline = time.monotonic() + TIMEOUT
                    print('LOGIN', flush=True)
            if sys.stdin in ready:
                answer = sys.stdin.readline()
                if not pending or answer not in ('OK\n', 'FAILED\n'):
                    return 1
                for peer in pending:
                    with peer:
                        try:
                            peer.sendall(answer.encode())
                        except OSError:
                            pass
                pending.clear()
                deadline = None
    finally:
        for peer in pending:
            peer.close()


def recover(client, config):
    """Wait for the normal login receiver, then load the pair it saved."""
    previous = tuple(config.environ.get(k) for k in CREDENTIALS)
    config.load()
    if previous == tuple(config.environ.get(k) for k in CREDENTIALS):
        with socket.socket(socket.AF_UNIX) as peer:
            peer.settimeout(TIMEOUT)
            try:
                peer.connect(str(DIRECTORY / 'request.sock'))
                print('登录失效，等待 Mac 微信授权，请保持命令运行。', file=sys.stderr, flush=True)
                if peer.recv(3, socket.MSG_WAITALL) != b'OK\n':
                    return False
            except OSError:
                return False
        config.load()
    cookie, device = (config.environ.get(k) for k in CREDENTIALS)
    if config.snapshot is None or not cookie or not device:
        return False
    client.cookie, client.device_id, client.cookies = cookie, device, None
    return True


def connected():
    try:
        with (DIRECTORY / 'listener.lock').open('r') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return (DIRECTORY / 'request.sock').is_socket()
    except FileNotFoundError:
        pass
    return False


if __name__ == '__main__':
    if sys.argv[1:] == ['status']:
        active = connected()
        print('Mac 授权监听已连接' if active else 'Mac 授权监听未连接')
        sys.exit(0 if active else 1)
    sys.exit(serve())
