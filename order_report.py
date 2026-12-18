"""未发货订单明细上报：拉取近一年已付款未发货明细、生成固定列 CSV 并经 Resend 发送。

设计原则：
- 仅使用 Python 标准库，无第三方依赖。
- 公开仓库安全：不包含硬编码私人邮箱或密钥，登录自动触发默认关闭（需显式开启）。
- 隐私与安全：邮件正文与日志绝不输出买家昵称、金额或凭据。
"""
import base64
import csv
from email.message import EmailMessage
from email.utils import make_msgid
import fcntl
import io
import json
import os
import re
import smtplib
import ssl
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

try:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
    try:
        SINGAPORE_TZ = ZoneInfo("Asia/Singapore")
    except ZoneInfoNotFoundError:
        SINGAPORE_TZ = timezone(timedelta(hours=8))
except ImportError:
    SINGAPORE_TZ = timezone(timedelta(hours=8))

import orders
from http_transport import NoRedirect

REPO_ROOT = Path(__file__).resolve().parent
DEFAULT_STATE_PATH = REPO_ROOT / "data" / "procurement-reconciliation" / "order-report-state.json"
DEFAULT_LOG_PATH = REPO_ROOT / "data" / "procurement-reconciliation" / "order-report.log"
DEFAULT_EXPORT_DIR = REPO_ROOT / "exports" / "procurement-reconciliation"
DEFAULT_SUBJECT_PREFIX = "[拼团采购对账] 订单明细"
RESEND_API_URL = "https://api.resend.com/emails"
REPORT_DAYS = 365
UNSHIPPED_STATUS = 2  # 已付款，未发货

REPORT_COLUMNS = [
    "sequence",
    "create_time",
    "buyer_nickname",
    "goods_uuid",
    "goods_title",
    "sku_uuid",
    "sku_title",
    "quantity",
    "shipped_quantity",
    "refunded_quantity",
]

TRUE_VALUES = {"1", "true", "yes", "on"}
SECRET_QUERY_RE = re.compile(r"([?&](?:code|state|uuid|token|key)=)[^\s&\"']+", re.IGNORECASE)
BEARER_RE = re.compile(r"(Bearer\s+)[^\s\"']+", re.IGNORECASE)


def fail(message):
    raise ValueError(message)


def now_singapore(now=None):
    if now is None:
        return datetime.now(SINGAPORE_TZ)
    if now.tzinfo is None:
        return now.replace(tzinfo=SINGAPORE_TZ)
    return now.astimezone(SINGAPORE_TZ)


def is_login_report_enabled(environ=None):
    env = os.environ if environ is None else environ
    value = str(env.get("PINTUANYA_LOGIN_REPORT", "")).strip().lower()
    return value in TRUE_VALUES


def resolve_state_path(state_path=None, environ=None):
    if state_path is not None:
        return Path(state_path)
    env = os.environ if environ is None else environ
    configured = str(env.get("PROCUREMENT_REPORT_STATE_FILE", "")).strip()
    return Path(configured) if configured else DEFAULT_STATE_PATH


def resolve_log_path(log_path=None, environ=None):
    if log_path is not None:
        return Path(log_path)
    env = os.environ if environ is None else environ
    configured = str(env.get("PROCUREMENT_REPORT_LOG_FILE", "")).strip()
    return Path(configured) if configured else DEFAULT_LOG_PATH


def sanitize_text(message, environ=None):
    """移除凭据、密钥和换行，避免日志或异常泄漏敏感信息。"""
    env = os.environ if environ is None else environ
    text = str(message or "")
    for key in ("PINTUANYA_COOKIE", "PINTUANYA_DEVICE_ID", "RESEND_API_KEY", "SMTP_PASS"):
        secret = env.get(key)
        if not secret:
            continue
        text = text.replace(secret, "[已隐藏]")
        if key == "PINTUANYA_COOKIE":
            for part in secret.split(";"):
                _, sep, value = part.strip().partition("=")
                if sep and value:
                    text = text.replace(value, "[已隐藏]")
    text = BEARER_RE.sub(r"\1[已隐藏]", text)
    text = SECRET_QUERY_RE.sub(r"\1[已隐藏]", text)
    return re.sub(r"[\r\n]+", " ", text).strip()


def append_log(log_path, level, message, *, now=None, environ=None):
    """写入单行安全日志（权限 0600），写入失败不抛出异常以免影响主流程。"""
    try:
        path = Path(log_path)
        if path.is_symlink():
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        stamp = now_singapore(now).strftime("%Y-%m-%d %H:%M:%S %z")
        line = f"[{stamp}] [{level}] {sanitize_text(message, environ)}\n"
        fd = os.open(path, os.O_CREAT | os.O_APPEND | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(line)
            handle.flush()
    except OSError:
        pass


# ---------- 持久化状态 ----------

def load_state(path):
    path = Path(path)
    if path.is_symlink():
        fail(f"状态文件是符号链接，拒绝读取: {path}")
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_state(path, state):
    """原子保存上报状态文件（权限 0600）。"""
    path = Path(path)
    if path.is_symlink():
        fail(f"状态文件是符号链接，拒绝写入: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".order-report-state-", suffix=".tmp", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(state, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except FileNotFoundError:
            pass
        raise


def reported_today(state_path, now=None):
    today_sg = now_singapore(now).date().isoformat()
    state = load_state(state_path)
    return state.get("last_report_date") == today_sg


# ---------- 数据提取与 CSV 生成 ----------

def parse_int(value, field_name, *, default=None):
    if value in (None, ""):
        if default is not None:
            return default
        fail(f"订单字段 {field_name} 缺失")
    if isinstance(value, bool):
        fail(f"订单字段 {field_name} 类型无效")
    try:
        return int(value)
    except (TypeError, ValueError):
        fail(f"订单字段 {field_name} 不是整数")


def format_create_time(raw):
    text = str(raw or "").strip()
    if not text:
        fail("订单缺少 create_time")
    normalized = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError:
        fail("订单 create_time 格式无效")
    if dt.tzinfo is not None:
        dt = dt.astimezone(SINGAPORE_TZ)
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def build_report_rows(order_list):
    """过滤已付款未发货订单中仍有未发数量的行，返回固定 10 列行数据与统计。"""
    rows = []
    order_ids = set()
    sku_keys = set()

    for order in order_list:
        if order.get("status") != UNSHIPPED_STATUS:
            continue
        sequence = parse_int(order.get("sequence"), "sequence")
        create_time = format_create_time(order.get("create_time"))
        buyer_nickname = str((order.get("user") or {}).get("nickname") or "")
        order_uid = str(order.get("order_uuid") or sequence)

        for item in order.get("order_item_list") or []:
            quantity = parse_int(item.get("quantity"), "quantity", default=0)
            shipped = parse_int(item.get("shipped_quantity"), "shipped_quantity", default=0)
            refunded = parse_int(item.get("refunded_quantity"), "refunded_quantity", default=0)
            if quantity - shipped - refunded <= 0:
                continue
            goods_uuid = str(item.get("goods_uuid") or "")
            goods_title = str(item.get("goods_title") or "")
            sku_uuid = str(item.get("sku_uuid") or "")
            sku_title = str(item.get("sku_title") or "")
            rows.append([
                sequence,
                create_time,
                buyer_nickname,
                goods_uuid,
                goods_title,
                sku_uuid,
                sku_title,
                quantity,
                shipped,
                refunded,
            ])
            order_ids.add(order_uid)
            sku_keys.add(sku_uuid if sku_uuid else (goods_uuid, sku_title))

    stats = {
        "order_count": len(order_ids),
        "row_count": len(rows),
        "sku_count": len(sku_keys),
    }
    return rows, stats


def render_csv(rows):
    """生成 UTF-8（无 BOM）CSV 字节内容，适合自动化解析。"""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(REPORT_COLUMNS)
    writer.writerows(rows)
    return buf.getvalue().encode("utf-8")


def write_private_bytes(path, data):
    """原子写入本地文件（权限 0600，拒绝符号链接）。"""
    path = Path(path)
    if path.is_symlink():
        fail(f"目标是符号链接，未写入: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".order-report-", suffix=".csv.tmp", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except FileNotFoundError:
            pass
        raise
    return path


def build_email_content(stats, *, now=None, subject_prefix=None):
    current = now_singapore(now)
    prefix = (subject_prefix or DEFAULT_SUBJECT_PREFIX).strip() or DEFAULT_SUBJECT_PREFIX
    batch_id = current.strftime("%Y%m%d-%H%M")
    subject_time = current.strftime("%Y-%m-%d %H:%M")
    snapshot_time = current.strftime("%Y-%m-%d %H:%M:%S +08:00")
    subject = f"{prefix} {subject_time}"
    body = "\n".join([
        f"batch_id: {batch_id}",
        f"快照时间: {snapshot_time}",
        f"订单数: {stats['order_count']}",
        f"商品行数: {stats['row_count']}",
        f"SKU 数: {stats['sku_count']}",
    ])
    filename = f"unshipped-orders-{batch_id}.csv"
    return {
        "batch_id": batch_id,
        "snapshot_time": snapshot_time,
        "subject": subject,
        "body": body,
        "filename": filename,
    }


# ---------- Resend 邮件发送 ----------

def parse_recipients(raw):
    recipients = [part.strip() for part in str(raw or "").split(",") if part.strip()]
    if not recipients:
        fail("未配置收件地址，请设置环境变量 PROCUREMENT_REPORT_TO")
    for address in recipients:
        if any(c in address for c in "\r\n\x00") or "@" not in address:
            fail("收件地址格式无效（PROCUREMENT_REPORT_TO）")
    return recipients


def send_resend_email(*, api_key, sender_address, recipients, subject, text, filename,
                      csv_bytes, timeout=30, urlopen=None):
    if not api_key or any(c in api_key for c in "\r\n\x00"):
        fail("未配置有效的 RESEND_API_KEY")
    if not sender_address or any(c in sender_address for c in "\r\n\x00"):
        fail("未配置发件地址，请设置环境变量 PROCUREMENT_REPORT_FROM")
    to_list = parse_recipients(recipients) if isinstance(recipients, str) else list(recipients)
    if not to_list:
        fail("未配置收件地址，请设置环境变量 PROCUREMENT_REPORT_TO")

    payload = {
        "from": sender_address.strip(),
        "to": to_list,
        "subject": subject,
        "text": text,
        "attachments": [
            {
                "filename": filename,
                "content": base64.b64encode(csv_bytes).decode("ascii"),
            }
        ],
    }
    request = urllib.request.Request(
        RESEND_API_URL,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Bearer {api_key.strip()}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "pintuanya-cli/0.1",
        },
    )
    opener = urlopen or (lambda req, timeout=timeout: urllib.request.build_opener(NoRedirect()).open(req, timeout=timeout))
    try:
        with opener(request, timeout=timeout) as response:
            status = getattr(response, "status", None) or getattr(response, "code", 200)
            raw_body = response.read()
    except urllib.error.HTTPError as error:
        detail = ""
        try:
            err_body = error.read()
            parsed = json.loads(err_body.decode("utf-8", errors="replace"))
            if isinstance(parsed, dict) and parsed.get("message"):
                detail = f": {parsed['message']}"
        except Exception:
            pass
        fail(f"Resend 发送失败（HTTP {error.code}）{detail}")
    except (urllib.error.URLError, OSError) as error:
        reason = getattr(error, "reason", error)
        fail(f"Resend 网络请求失败: {reason}")

    if not 200 <= status < 300:
        fail(f"Resend 发送失败（HTTP {status}）")
    try:
        data = json.loads(raw_body.decode("utf-8"))
    except ValueError:
        fail("Resend 响应不是有效 JSON")
    if not isinstance(data, dict) or not data.get("id"):
        fail("Resend 响应缺少邮件 ID")
    return str(data["id"])


def send_smtp_email(*, host, port, user, password, sender_address, recipients, subject, text,
                    filename, csv_bytes, timeout=30, smtp_ssl_class=None, smtp_class=None):
    if not host or any(c in host for c in "\r\n\x00 "):
        fail("未配置有效的 SMTP_HOST")
    if type(port) is not int or not 1 <= port <= 65535:
        fail("SMTP_PORT 必须是 1 到 65535 之间的整数")
    if not user or any(c in user for c in "\r\n\x00"):
        fail("未配置有效的 SMTP_USER")
    if not password or any(c in password for c in "\r\n\x00"):
        fail("未配置有效的 SMTP_PASS")
    from_addr = (sender_address or user).strip()
    if any(c in from_addr for c in "\r\n\x00"):
        fail("发件地址格式无效（PROCUREMENT_REPORT_FROM）")
    to_list = parse_recipients(recipients) if isinstance(recipients, str) else list(recipients)
    if not to_list:
        fail("未配置收件地址，请设置环境变量 PROCUREMENT_REPORT_TO")

    msg = EmailMessage()
    sender_domain = from_addr.rsplit("@", 1)[-1].rstrip(">") if "@" in from_addr else None
    msg_id = make_msgid(domain=sender_domain or None)
    msg["Message-ID"] = msg_id
    msg["From"] = from_addr
    msg["To"] = ", ".join(to_list)
    msg["Subject"] = subject
    msg.set_content(text, subtype="plain", charset="utf-8")
    msg.add_attachment(csv_bytes, maintype="text", subtype="csv", filename=filename)

    context = ssl.create_default_context()
    ssl_cls = smtp_ssl_class or smtplib.SMTP_SSL
    plain_cls = smtp_class or smtplib.SMTP
    try:
        if port == 465:
            with ssl_cls(host.strip(), port, timeout=timeout, context=context) as server:
                server.login(user.strip(), password)
                server.send_message(msg)
        else:
            with plain_cls(host.strip(), port, timeout=timeout) as server:
                server.ehlo()
                server.starttls(context=context)
                server.ehlo()
                server.login(user.strip(), password)
                server.send_message(msg)
    except smtplib.SMTPAuthenticationError as error:
        fail(f"SMTP 认证失败（代码 {error.smtp_code}），请检查 SMTP_USER 和授权码 SMTP_PASS")
    except smtplib.SMTPException as error:
        fail(f"SMTP 发送失败: {error}")
    except OSError as error:
        fail(f"SMTP 网络连接失败: {error}")
    return msg_id


def resolve_mail_config(env):
    """解析邮件发送配置，支持 SMTP（如 QQ 邮箱）或 Resend HTTP API。"""
    recipients = parse_recipients(env.get("PROCUREMENT_REPORT_TO", ""))
    mode = str(env.get("PROCUREMENT_REPORT_TRANSPORT", "")).strip().lower()
    has_smtp = any(str(env.get(k, "")).strip() for k in ("SMTP_HOST", "SMTP_USER", "SMTP_PASS"))
    has_resend = bool(str(env.get("RESEND_API_KEY", "")).strip())

    if not mode:
        if has_smtp:
            mode = "smtp"
        elif has_resend:
            mode = "resend"
        else:
            fail("未配置发信凭据：请配置 SMTP（SMTP_HOST/SMTP_USER/SMTP_PASS）或 Resend（RESEND_API_KEY/PROCUREMENT_REPORT_FROM）")

    if mode == "smtp":
        host = str(env.get("SMTP_HOST", "")).strip()
        port_raw = str(env.get("SMTP_PORT", "")).strip() or "465"
        port = parse_int(port_raw, "SMTP_PORT")
        user = str(env.get("SMTP_USER", "")).strip()
        password = str(env.get("SMTP_PASS", "")).strip()
        sender_address = str(env.get("PROCUREMENT_REPORT_FROM", "")).strip() or user
        if not host:
            fail("未配置 SMTP_HOST（例如 QQ 邮箱为 smtp.qq.com）")
        if not user:
            fail("未配置 SMTP_USER（发件邮箱账号）")
        if not password:
            fail("未配置 SMTP_PASS（邮箱授权码/密码）")
        return {
            "transport": "smtp",
            "host": host,
            "port": port,
            "user": user,
            "password": password,
            "sender_address": sender_address,
            "recipients": recipients,
        }

    if mode == "resend":
        api_key = str(env.get("RESEND_API_KEY", "")).strip()
        sender_address = str(env.get("PROCUREMENT_REPORT_FROM", "")).strip()
        if not api_key:
            fail("未配置 RESEND_API_KEY")
        if not sender_address:
            fail("未配置发件地址，请设置环境变量 PROCUREMENT_REPORT_FROM")
        return {
            "transport": "resend",
            "api_key": api_key,
            "sender_address": sender_address,
            "recipients": recipients,
        }

    fail("PROCUREMENT_REPORT_TRANSPORT 仅支持 smtp 或 resend")


# ---------- 核心上报函数与登录后异步触发 ----------

def _resolve_client_and_group(client, group, env):
    import pintuanya
    if client is None:
        client = pintuanya.Client(env.get("PINTUANYA_COOKIE"))
    selector = group or env.get("PINTUANYA_GROUP")
    if not selector:
        fail("未配置目标拼团，请通过 --group 或环境变量 PINTUANYA_GROUP 指定")
    group_uuid = pintuanya.resolve_group(client, selector)
    return client, group_uuid


def report_unshipped_orders(
    client=None,
    group=None,
    *,
    dry_run=False,
    output=None,
    auto=False,
    days=REPORT_DAYS,
    pause=0.5,
    now=None,
    environ=None,
    state_path=None,
    log_path=None,
    sender=None,
):
    """拉取近一年未发货订单明细，生成固定列 CSV 并通过 SMTP 或 Resend 发送。

    - dry_run=True：仅写 CSV 到本地并返回主题/正文，不发送邮件、不更新已上报日期。
    - auto=True：登录后自动模式，按 Asia/Singapore 日期每天最多上报一次，带文件锁防并发重发。
    - 上报失败时绝不写入当天已上报状态，确保下次登录自动重试。
    """
    env = os.environ if environ is None else environ
    if type(days) is not int or days <= 0:
        fail("--days 必须是大于零的整数")
    current = now_singapore(now)
    today_sg = current.date().isoformat()
    resolved_state = resolve_state_path(state_path, env)
    resolved_log = resolve_log_path(log_path, env)

    lock_handle = None
    if auto:
        resolved_state.parent.mkdir(parents=True, exist_ok=True)
        lock_path = Path(str(resolved_state) + ".lock")
        if lock_path.is_symlink():
            fail(f"锁文件是符号链接，拒绝操作: {lock_path}")
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        lock_handle = os.fdopen(fd, "a")
        try:
            fcntl.flock(lock_handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lock_handle.close()
            append_log(resolved_log, "INFO", "自动上报跳过：已有上报进程正在运行", now=current, environ=env)
            return {"sent": False, "skipped": True, "reason": "already_running", "dry_run": dry_run}

    try:
        if auto and reported_today(resolved_state, current):
            append_log(resolved_log, "INFO", f"自动上报跳过：今日（{today_sg}）已上报", now=current, environ=env)
            return {"sent": False, "skipped": True, "reason": "already_reported_today", "dry_run": dry_run}

        mail_config = None
        if not dry_run:
            # 发信前先校验必要发信配置，避免白白拉取全量订单后再失败。
            mail_config = resolve_mail_config(env)

        active_client, group_uuid = _resolve_client_and_group(client, group, env)
        end_day = current.date()
        start_day = end_day - timedelta(days=days - 1)
        order_list = orders.fetch_orders(
            active_client,
            group_uuid,
            [UNSHIPPED_STATUS],
            start_day,
            end_day,
            pause=pause,
        )
        rows, stats = build_report_rows(order_list)
        csv_bytes = render_csv(rows)
        email_meta = build_email_content(
            stats,
            now=current,
            subject_prefix=env.get("PROCUREMENT_REPORT_SUBJECT_PREFIX"),
        )

        if dry_run:
            target = Path(output) if output else DEFAULT_EXPORT_DIR / email_meta["filename"]
            written = write_private_bytes(target, csv_bytes)
            append_log(
                resolved_log,
                "INFO",
                f"dry-run 完成 batch={email_meta['batch_id']} orders={stats['order_count']} "
                f"rows={stats['row_count']} skus={stats['sku_count']} file={written}",
                now=current,
                environ=env,
            )
            return {
                "sent": False,
                "skipped": False,
                "dry_run": True,
                "batch_id": email_meta["batch_id"],
                "snapshot_time": email_meta["snapshot_time"],
                "subject": email_meta["subject"],
                "body": email_meta["body"],
                "filename": email_meta["filename"],
                "output_path": str(written),
                "order_count": stats["order_count"],
                "row_count": stats["row_count"],
                "sku_count": stats["sku_count"],
                "message_id": None,
            }

        if mail_config["transport"] == "smtp":
            send_fn = sender or send_smtp_email
            message_id = send_fn(
                host=mail_config["host"],
                port=mail_config["port"],
                user=mail_config["user"],
                password=mail_config["password"],
                sender_address=mail_config["sender_address"],
                recipients=mail_config["recipients"],
                subject=email_meta["subject"],
                text=email_meta["body"],
                filename=email_meta["filename"],
                csv_bytes=csv_bytes,
            )
        else:
            send_fn = sender or send_resend_email
            message_id = send_fn(
                api_key=mail_config["api_key"],
                sender_address=mail_config["sender_address"],
                recipients=mail_config["recipients"],
                subject=email_meta["subject"],
                text=email_meta["body"],
                filename=email_meta["filename"],
                csv_bytes=csv_bytes,
            )
        save_state(
            resolved_state,
            {
                "last_report_date": today_sg,
                "last_batch_id": email_meta["batch_id"],
                "last_reported_at": current.isoformat(),
                "order_count": stats["order_count"],
                "row_count": stats["row_count"],
                "sku_count": stats["sku_count"],
                "message_id": message_id,
            },
        )
        append_log(
            resolved_log,
            "INFO",
            f"上报成功 mode={'auto' if auto else 'manual'} transport={mail_config['transport']} "
            f"batch={email_meta['batch_id']} orders={stats['order_count']} rows={stats['row_count']} "
            f"skus={stats['sku_count']} message_id={message_id}",
            now=current,
            environ=env,
        )
        return {
            "sent": True,
            "skipped": False,
            "dry_run": False,
            "batch_id": email_meta["batch_id"],
            "snapshot_time": email_meta["snapshot_time"],
            "subject": email_meta["subject"],
            "body": email_meta["body"],
            "filename": email_meta["filename"],
            "output_path": None,
            "order_count": stats["order_count"],
            "row_count": stats["row_count"],
            "sku_count": stats["sku_count"],
            "message_id": message_id,
        }
    except Exception as error:
        append_log(
            resolved_log,
            "ERROR",
            f"上报失败 mode={'auto' if auto else 'manual'} reason={error}",
            now=current,
            environ=env,
        )
        raise
    finally:
        if lock_handle is not None:
            try:
                fcntl.flock(lock_handle, fcntl.LOCK_UN)
            finally:
                lock_handle.close()


def trigger_after_login(config, *, disabled=False, now=None, spawner=None, output=None):
    """auth-login 成功后异步触发当日首次上报。

    - 默认关闭（需设置 PINTUANYA_LOGIN_REPORT=1），对未配置用户零影响。
    - 任何异常仅记日志，绝不影响登录成功结果。
    """
    env = config.environ if config is not None else os.environ
    if disabled or not is_login_report_enabled(env):
        return False
    log_path = resolve_log_path(None, env)
    state_path = resolve_state_path(None, env)
    try:
        current = now_singapore(now)
        if reported_today(state_path, current):
            return False
        cli_path = REPO_ROOT / "pintuanya.py"
        cmd = [sys.executable, str(cli_path)]
        if config is not None and config.path is not None:
            cmd += ["--env-file", str(config.path)]
        else:
            cmd += ["--no-env-file"]
        cmd += ["report-orders", "--auto"]
        if spawner is not None:
            spawner(cmd)
        else:
            subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                close_fds=True,
                env=dict(env),
            )
        append_log(log_path, "INFO", "auth-login 已触发后台订单明细上报", now=current, environ=env)
        if output is not None:
            print(f"已触发后台订单明细上报（日志: {log_path}）", file=output, flush=True)
        return True
    except Exception as error:
        append_log(log_path, "ERROR", f"触发后台订单明细上报失败: {error}", now=now, environ=env)
        return False


def _build_client(config, env):
    import pintuanya
    client = pintuanya.Client(env.get("PINTUANYA_COOKIE"))
    if config is not None and config.source == "配置文件":
        client.persist_cookie = lambda updated: config.save(updated, client.device_id)
    return client


def run_cli(client, group, args, *, config=None, environ=None):
    env = os.environ if environ is None else environ
    if getattr(args, "auto", False):
        resolved_log = resolve_log_path(None, env)
        try:
            active_client = client or _build_client(config, env)
        except Exception as error:
            append_log(resolved_log, "ERROR", f"上报失败 mode=auto reason={error}", environ=env)
            return
        try:
            report_unshipped_orders(
                client=active_client,
                group=group,
                dry_run=False,
                auto=True,
                days=args.days,
                environ=env,
            )
        except Exception:
            # report_unshipped_orders 内部已记录脱敏失败原因，自动模式不中断登录或其它命令。
            return
        return

    active_client = client or _build_client(config, env)
    result = report_unshipped_orders(
        client=active_client,
        group=group,
        dry_run=args.dry_run,
        output=args.output,
        auto=False,
        days=args.days,
        environ=env,
    )
    if result["dry_run"]:
        print(f"主题: {result['subject']}")
        print("正文:")
        print(result["body"])
        print(f"附件已生成: {result['output_path']}")
    else:
        print(
            f"订单明细已上报: batch={result['batch_id']}；"
            f"订单 {result['order_count']} 单、商品行 {result['row_count']} 行、SKU {result['sku_count']} 个；"
            f"邮件 ID: {result['message_id']}"
        )
