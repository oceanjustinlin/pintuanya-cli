"""Interactive login in an ephemeral browser, followed by a server-only save."""
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import time
from urllib.parse import parse_qs, urlsplit

from login import API_CHECK, SITE, site_url


def is_callback(url, state):
    try:
        parsed = site_url(url, {'/auth'})
        query = parse_qs(parsed.query, keep_blank_values=True)
        return bool(state and query.get('state') == [state] and
                    len(query.get('code', [])) == 1 and query['code'][0])
    except ValueError:
        return False


def browser_pair(deadline):
    try:
        from playwright.sync_api import sync_playwright, TimeoutError as BrowserTimeout
    except ImportError:
        raise ValueError('请在当前 Python 环境安装 playwright 并安装 Google Chrome') from None

    def remaining():
        return max(1, int((deadline - time.monotonic()) * 1000))

    # Do not enable Playwright protocol logs containing OAuth URLs.
    for name in ('DEBUG', 'PWDEBUG', 'PLAYWRIGHT_DEBUG_LOG'):
        os.environ.pop(name, None)
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel='chrome', headless=False,
                                         timeout=remaining(), args=['--disable-logging'])
            try:
                context = browser.new_context(locale='zh-CN', service_workers='block')
                page = context.new_page()
                with page.expect_response(
                    lambda r: r.url.split('?')[0] == SITE + '/api/v1/wx/login-params',
                    timeout=remaining()
                ) as params:
                    page.goto(SITE + '/login', wait_until='domcontentloaded', timeout=remaining())
                response = params.value
                state = response.json()['data']['state']
                device = response.request.headers['x-device-id']
                if not device or not state:
                    raise ValueError()
                print('请在新窗口点击微信快捷登录，并在 Mac 微信确认授权。', flush=True)
                callback = page.wait_for_event('response', predicate=lambda r: is_callback(r.url, state),
                                               timeout=remaining())
                if not 200 <= callback.status < 400:
                    raise ValueError()
                callback.finished()
                cookies = context.cookies(API_CHECK)
                if not cookies:
                    raise ValueError()
                return '; '.join(c['name'] + '=' + c['value'] for c in cookies), device
            finally:
                browser.close()
    except BrowserTimeout:
        raise ValueError('快捷登录超时，未同步服务器。可重新运行或使用原扫码登录。') from None
    except Exception:
        raise ValueError('快捷登录未完成，请检查 Chrome、微信登录状态和授权回调。未同步服务器。') from None


def send_pair(remote, cookie, device, no_report, no_hooks, timeout):
    # Ship the receiver without installing files or modifying the remote checkout.
    receiver = Path(__file__).with_name('login_receiver.py').read_text(encoding='utf-8')
    command = 'cd ~/pintuanya-cli && python3 -B -c ' + shlex.quote(receiver)
    payload = json.dumps(dict(cookie=cookie, device=device, no_report=no_report, no_hooks=no_hooks))
    uncertain = 'SSH 同步结果未确认，请先在服务器 ~/pintuanya-cli 运行 auth-status 回查'
    try:
        result = subprocess.run(
            ['ssh', '-T', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
             '-o', 'ConnectTimeout=10', remote, command],
            input=payload.encode(), capture_output=True, timeout=timeout)
    except (subprocess.TimeoutExpired, KeyboardInterrupt):
        raise ValueError(uncertain) from None
    status = result.stdout.rstrip().rpartition(b'\n')[2]
    if result.returncode == 0 and status == b'PTY_SYNC_VERIFIED':
        return
    if status == b'PTY_SYNC_DENIED':
        from pintuanya import LoginError
        raise LoginError('服务器拒绝新登录，未保存')
    if status == b'PTY_SYNC_READBACK_FAILED':
        raise ValueError('服务器已保存，但独立进程回查未通过，未触发登录后任务')
    if status == b'PTY_SYNC_HOOK_FAILED':
        raise ValueError('服务器登录已恢复，但登录后任务启动异常')
    if status in (b'PTY_SYNC_FAILED', b'PTY_SYNC_INVALID'):
        raise ValueError('服务器校验或保存失败，请检查远端 CLI 和配置')
    raise ValueError(uncertain)


def sync_login(args, verify, deadline):
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]*', args.remote):
        raise ValueError('--remote 需要 SSH 主机别名')
    if not 1 <= args.timeout <= 600:
        raise ValueError('--timeout 必须在 1 到 600 秒之间')
    cookie, device = browser_pair(deadline)
    os.environ.setdefault('PINTUANYA_TRANSPORT', 'curl')
    cookie = verify(cookie, device)
    left = deadline - time.monotonic()
    if not cookie or left <= 0:
        raise ValueError('本机未取得有效登录或已超时，未同步服务器')
    print('本机校验通过，正在同步服务器。', flush=True)
    send_pair(args.remote, cookie, device, args.no_report, args.no_hooks, left)
    print('服务器凭据已保存，独立进程登录检查通过。Mac 登录配置未修改。')
