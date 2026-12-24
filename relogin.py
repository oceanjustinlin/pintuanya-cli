"""Mac LaunchAgent for checking a remote CLI and requesting interactive login."""
import argparse
import fcntl
import os
from pathlib import Path
import plistlib
import re
import shlex
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parent
PYTHON = ROOT / '.venv/bin/python'
LABEL = 'com.pintuanya.cli.relogin'
PLIST = Path.home() / 'Library/LaunchAgents' / (LABEL + '.plist')
STATE = Path.home() / 'Library/Application Support' / LABEL
INTERVAL = 15 * 60
COOLDOWN = 60 * 60

# Use Client.check without a persistence callback. Only an explicit LoginError
# may wake Chrome. A shell failure or Python argument error can also exit 2.
PROBE = """
import os
from auth_config import AuthConfig, CREDENTIALS
from pintuanya import Client, LoginError
config = AuthConfig()
config.load()
if config.snapshot is None or not all(os.getenv(key) for key in CREDENTIALS):
    raise SystemExit(1)
try:
    Client(os.environ['PINTUANYA_COOKIE']).check()
except LoginError:
    print('PTY_LOGIN_REJECTED')
    raise SystemExit(2)
print('PTY_LOGIN_VALID')
"""


def probe(remote):
    command = 'cd ~/pintuanya-cli && python3 -B -c ' + shlex.quote(PROBE)
    try:
        result = subprocess.run(
            ['/usr/bin/ssh', '-T', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
             '-o', 'ConnectTimeout=10', remote, command],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=50)
    except (OSError, subprocess.TimeoutExpired):
        return 1
    marker = result.stdout.rstrip().rpartition(b'\n')[2]
    if result.returncode == 2 and marker == b'PTY_LOGIN_REJECTED':
        return 2
    if result.returncode == 0 and marker == b'PTY_LOGIN_VALID':
        return 0
    return 1


def run(remote):
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    stamp = STATE / remote
    with stamp.open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        status = probe(remote)
        if status == 0:
            if stamp.stat().st_size:
                lock.truncate(0)
            return 0
        if status != 2:
            return 1
        if stamp.stat().st_size and time.time() - stamp.stat().st_mtime < COOLDOWN:
            return 2
        lock.truncate(0)
        lock.write('pending')
        lock.flush()
        result = subprocess.run(
            [str(PYTHON), str(ROOT / 'pintuanya.py'), '--no-env-file', 'auth-login',
             '--wechat-desktop', '--remote', remote, '--timeout', '360'],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if result.returncode:
            return 2
        lock.truncate(0)
        return 0


def install(remote):
    if sys.platform != 'darwin' or not PYTHON.is_file():
        raise SystemExit('请在 Mac 项目目录先安装 .venv 和 Playwright')
    subprocess.run([str(PYTHON), '-c', 'import playwright.sync_api'], check=True)
    settings = dict(Label=LABEL, RunAtLoad=True, StartInterval=INTERVAL,
                    LimitLoadToSessionType='Aqua',
                    ProgramArguments=[str(PYTHON), str(ROOT / 'relogin.py'), 'run', remote])
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    with PLIST.open('xb') as handle:
        plistlib.dump(settings, handle)
    subprocess.run(['launchctl', 'bootstrap', f'gui/{os.getuid()}', str(PLIST)], check=True)
    print('已启用自动登录检查')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['probe', 'run', 'install', 'uninstall'])
    parser.add_argument('remote', nargs='?')
    args = parser.parse_args()
    if args.action == 'uninstall':
        if args.remote:
            parser.error('uninstall 无须指定主机')
        subprocess.run(['launchctl', 'bootout', f'gui/{os.getuid()}/{LABEL}'], check=True)
        PLIST.unlink()
        return 0
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]*', args.remote or ''):
        parser.error('请指定有效 SSH 别名')
    if args.action == 'install':
        install(args.remote)
        return 0
    status = probe(args.remote) if args.action == 'probe' else run(args.remote)
    print(['登录有效', '无法确认登录状态', '登录被拒绝，尚未恢复'][status])
    return status


if __name__ == '__main__':
    sys.exit(main())
