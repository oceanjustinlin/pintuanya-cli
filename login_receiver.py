"""Run from the remote CLI directory via SSH. Only stdin carries credentials."""
import json
import os
import subprocess
import sys


def after_login(config, no_report):
    spawned = False
    try:
        import order_report
        spawned = order_report.trigger_after_login(config, disabled=no_report, output=sys.stdout)
    except Exception:
        pass
    import rotation
    rotation.login_hook(config, delay=30 if spawned else 0)


def receive(stream):
    from auth import normalize_cookie
    from auth_config import AuthConfig, CREDENTIALS
    from pintuanya import Client, LoginError

    config = AuthConfig()
    config.load()
    data = json.load(stream)
    cookie = normalize_cookie(data['cookie'])
    device = data['device']
    if not device or any(c in device for c in '\r\n\0'):
        return 'INVALID'
    client = Client(cookie)
    client.device_id = device
    try:
        client.check()
    except LoginError:
        return 'DENIED'
    if not client.cookie:
        return 'INVALID'
    config.save(client.cookie, device)
    # A fresh CLI must authenticate from disk without inherited credentials.
    env = {k: v for k, v in os.environ.items() if k not in CREDENTIALS}
    try:
        result = subprocess.run([sys.executable, 'pintuanya.py', 'check'],
                                env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=40)
        if result.returncode:
            return 'READBACK_FAILED'
        config.load()
        if config.environ.get('PINTUANYA_DEVICE_ID') != device:
            return 'READBACK_FAILED'
    except Exception:
        return 'READBACK_FAILED'
    if not data['no_hooks']:
        try:
            after_login(config, data['no_report'])
        except Exception:
            return 'HOOK_FAILED'
    return 'VERIFIED'


if __name__ == '__main__':
    try:
        status = receive(sys.stdin)
    except Exception:
        status = 'FAILED'
    print('PTY_SYNC_' + status)
    sys.exit(0 if status == 'VERIFIED' else 1)
