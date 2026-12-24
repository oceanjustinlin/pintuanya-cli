"""按需使用 Mac 微信授权，执行服务器上的拼团呀命令。"""
import argparse
import fcntl
import os
from pathlib import Path
import re
import plistlib
import shlex
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
PYTHON = ROOT / '.venv/bin/python'
LABEL = 'com.pintuanya.cli.relogin'
BRIDGE = 'com.pintuanya.cli.bridge'
AGENTS = Path.home() / 'Library/LaunchAgents'
STATE = Path.home() / 'Library/Application Support' / LABEL
SSH = ['/usr/bin/ssh', '-T', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
       '-o', 'ConnectTimeout=10']
BUSINESS = {'groups', 'check', 'categories', 'catalog-list', 'upload-image', 'image-status',
            'catalog-plan', 'catalog-apply', 'list', 'get', 'export', 'plan', 'plan-category-lock',
            'apply', 'orders', 'orders-export', 'order-plan', 'order-apply'}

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
            [*SSH, remote, command],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=50)
    except (OSError, subprocess.TimeoutExpired):
        return 1
    marker = result.stdout.rstrip().rpartition(b'\n')[2]
    if result.returncode == 2 and marker == b'PTY_LOGIN_REJECTED':
        return 2
    if result.returncode == 0 and marker == b'PTY_LOGIN_VALID':
        return 0
    return 1


def ensure_login(remote, *, requested=False):
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (STATE / remote).open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print('已有登录检查或授权正在进行，本次未执行业务命令', file=sys.stderr)
            return 1
        status = 2 if requested else probe(remote)
        if status == 0:
            return 0
        if status != 2:
            print('无法确认服务器登录状态，请检查 SSH、网络和配置', file=sys.stderr)
            return 1
        # Keep stdout clean for JSON/CSV consumers.
        result = subprocess.run(
            [str(PYTHON), str(ROOT / 'pintuanya.py'), '--no-env-file', 'auth-login',
             '--wechat-desktop', '--remote', remote, '--timeout', '360'],
            stdin=subprocess.DEVNULL, stdout=sys.stderr)
        return 2 if result.returncode else 0


def run(remote, command):
    status = ensure_login(remote)
    if status:
        return status
    # Never replay a business command, even on login failure or lost SSH.
    shell = 'cd ~/pintuanya-cli && exec python3 pintuanya.py ' + shlex.join(command)
    return subprocess.run([*SSH, remote, shell]).returncode


def listen(remote):
    command = 'cd ~/pintuanya-cli && exec python3 -Bu login_bridge.py'
    options = ['-o', 'ServerAliveInterval=30', '-o', 'ServerAliveCountMax=3',
               '-o', 'ControlPath=none', '-o', 'ClearAllForwardings=yes']
    with subprocess.Popen([*SSH, *options, remote, command], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE) as ssh:
        try:
            if ssh.stdout.readline(32) != b'READY\n':
                return 1
            print('已连接服务器，等待业务命令请求。', flush=True)
            while ssh.stdout.readline(32) == b'LOGIN\n':
                status = ensure_login(remote, requested=True)
                ssh.stdin.write(b'OK\n' if status == 0 else b'FAILED\n')
                ssh.stdin.flush()
            return 1
        finally:
            ssh.terminate()


def install(remote):
    if sys.platform != 'darwin' or not PYTHON.is_file():
        raise SystemExit('请在 Mac 上先安装项目虚拟环境和 Playwright')
    subprocess.run([str(PYTHON), '-c', 'import playwright.sync_api'], check=True)
    subprocess.run([*SSH, remote, 'cd ~/pintuanya-cli && test -f login_bridge.py'], check=True)
    plist = AGENTS / (BRIDGE + '.plist')
    settings = dict(Label=BRIDGE, KeepAlive=True, ThrottleInterval=60,
                    LimitLoadToSessionType='Aqua',
                    ProgramArguments=[str(PYTHON), str(ROOT / 'relogin.py'), 'listen', remote])
    AGENTS.mkdir(parents=True, exist_ok=True)
    if plist.exists():
        raise SystemExit('已安装，重新配置前请先 uninstall')
    with plist.open('xb') as handle:
        plistlib.dump(settings, handle)
    try:
        subprocess.run(['launchctl', 'bootstrap', f'gui/{os.getuid()}', str(plist)], check=True)
    except Exception:
        plist.unlink(missing_ok=True)
        raise
    print('已安装 Mac 授权监听。请在服务器运行 python3 login_bridge.py status 核对连接。')


def uninstall():
    for label in (LABEL, BRIDGE):
        service = f'gui/{os.getuid()}/{label}'
        if subprocess.run(['launchctl', 'print', service], capture_output=True).returncode == 0:
            subprocess.run(['launchctl', 'bootout', service], check=True)
        (AGENTS / (label + '.plist')).unlink(missing_ok=True)
    print('已移除 Mac 授权监听和旧版定时检查')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest='action', required=True)
    actions.add_parser('uninstall', help='移除 Mac 授权监听和旧版定时检查')
    actions.add_parser('install', help='安装 Mac 授权监听').add_argument('remote')
    actions.add_parser('listen', help='前台监听服务器登录请求').add_argument('remote')
    actions.add_parser('probe', help='只读检查，不唤起授权').add_argument('remote')
    business = actions.add_parser('run', help='按需登录并执行服务器业务命令')
    business.add_argument('remote')
    business.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    if args.action == 'uninstall':
        uninstall()
        return 0
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]*', args.remote):
        parser.error('请指定有效 SSH 别名')
    if args.action == 'install':
        install(args.remote)
        return 0
    if args.action == 'listen':
        return listen(args.remote)
    if args.action == 'probe':
        status = probe(args.remote)
        print(['登录有效', '无法确认登录状态', '登录被拒绝，尚未恢复'][status])
        return status
    command = args.command
    if command[:1] == ['--group']:
        command = command[2:]
    elif command and command[0].startswith('--group='):
        command = command[1:]
    if not command or command[0] not in BUSINESS:
        parser.error('请指定业务命令，例如 run my-server orders --limit 5')
    if any(arg.startswith(('--env-file', '--no-env-file')) for arg in args.command):
        parser.error('按需登录仅支持服务器默认配置')
    return run(args.remote, args.command)


if __name__ == '__main__':
    sys.exit(main())
