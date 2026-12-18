import base64
import csv
import fcntl
import io
import json
import os
import stat
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import order_report
import pintuanya
from test_orders import FakeClient, make_order


class ReportClient(FakeClient):
    """支持 /groupon/batch 和 /order/batch 的假客户端。"""

    def __init__(self, by_status, items=None, group_uuid="g1"):
        super().__init__(by_status, items=items)
        self.group_uuid = group_uuid

    def groups(self):
        return [{"groupon_uuid": self.group_uuid, "title": "测试拼团"}]


class BuildRowsAndCsvTest(unittest.TestCase):
    def test_filters_unshipped_rows_and_formats_fixed_columns(self):
        order_paid = make_order(
            "o1",
            status=2,
            sequence=1001,
            ctime="2026-12-18T07:30:05Z",  # 2026-12-18 15:30:05 Asia/Singapore
            user={"nickname": "神秘买家A", "remark": ""},
            number_of_product_types=4,
            order_item_list=[
                # 正常未发
                {"goods_uuid": "g1", "goods_title": "专辑A", "sku_uuid": "s1", "sku_title": "普通版",
                 "quantity": 2, "shipped_quantity": 0, "refunded_quantity": 0, "price": 19900, "paid_amount": 39800},
                # 部分发货、仍有未发（2 - 1 - 0 = 1 > 0）
                {"goods_uuid": "g2", "goods_title": "专辑B", "sku_uuid": "s2", "sku_title": "限定版",
                 "quantity": 2, "shipped_quantity": 1, "refunded_quantity": 0, "price": 29900, "paid_amount": 59800},
                # 已全发（应过滤）
                {"goods_uuid": "g3", "goods_title": "专辑C", "sku_uuid": "s3", "sku_title": "已发版",
                 "quantity": 1, "shipped_quantity": 1, "refunded_quantity": 0, "price": 10000, "paid_amount": 10000},
                # 已全退（1 - 0 - 1 = 0，应过滤）
                {"goods_uuid": "g4", "goods_title": "专辑D", "sku_uuid": "s4", "sku_title": "已退版",
                 "quantity": 1, "shipped_quantity": 0, "refunded_quantity": 1, "price": 10000, "paid_amount": 10000},
            ],
        )
        # 整单已全退的 status=2 订单（不应计入订单数）
        order_fully_refunded = make_order(
            "o2",
            status=2,
            sequence=1002,
            ctime="2026-12-18T12:00:00+08:00",
            user={"nickname": "已退买家", "remark": ""},
            number_of_product_types=1,
            order_item_list=[
                {"goods_uuid": "g1", "goods_title": "专辑A", "sku_uuid": "s1", "sku_title": "普通版",
                 "quantity": 1, "shipped_quantity": 0, "refunded_quantity": 1},
            ],
        )
        # 非未发货状态（应过滤）
        order_shipped = make_order("o3", status=3, sequence=1003, ctime="2026-12-18T12:00:00+08:00")

        rows, stats = order_report.build_report_rows([order_paid, order_fully_refunded, order_shipped])
        self.assertEqual(stats, {"order_count": 1, "row_count": 2, "sku_count": 2})
        self.assertEqual(rows[0], [1001, "2026-12-18 15:30:05", "神秘买家A", "g1", "专辑A", "s1", "普通版", 2, 0, 0])
        self.assertEqual(rows[1], [1001, "2026-12-18 15:30:05", "神秘买家A", "g2", "专辑B", "s2", "限定版", 2, 1, 0])

        raw_csv = order_report.render_csv(rows)
        self.assertFalse(raw_csv.startswith(b"\xef\xbb\xbf"))
        parsed = list(csv.reader(io.StringIO(raw_csv.decode("utf-8"))))
        self.assertEqual(parsed[0], [
            "sequence", "create_time", "buyer_nickname", "goods_uuid", "goods_title",
            "sku_uuid", "sku_title", "quantity", "shipped_quantity", "refunded_quantity",
        ])
        self.assertNotIn("是否已采购", parsed[0])
        for forbidden in ("price", "paid_amount", "refunded_amount", "amount"):
            self.assertNotIn(forbidden, parsed[0])
        self.assertEqual(parsed[1][0], "1001")
        self.assertEqual(parsed[1][1], "2026-12-18 15:30:05")
        self.assertEqual(parsed[1][2], "神秘买家A")

    def test_email_subject_and_body_use_singapore_time_without_pii_or_amounts(self):
        utc_now = datetime(2026, 12, 18, 7, 30, 5, tzinfo=timezone.utc)
        meta = order_report.build_email_content({"order_count": 3, "row_count": 5, "sku_count": 4}, now=utc_now)
        self.assertEqual(meta["batch_id"], "20261218-1530")
        self.assertEqual(meta["subject"], "[拼团采购对账] 订单明细 2026-12-18 15:30")
        self.assertEqual(meta["filename"], "unshipped-orders-20261218-1530.csv")
        self.assertEqual(
            meta["body"],
            "batch_id: 20261218-1530\n快照时间: 2026-12-18 15:30:05 +08:00\n订单数: 3\n商品行数: 5\nSKU 数: 4",
        )


class ResendSenderTest(unittest.TestCase):
    def test_resend_request_payload_and_headers(self):
        captured = {}

        def fake_urlopen(req, timeout=30):
            captured["url"] = req.full_url
            captured["method"] = req.get_method()
            captured["headers"] = {k.lower(): v for k, v in req.header_items()}
            captured["payload"] = json.loads(req.data.decode("utf-8"))
            resp = io.BytesIO(b'{"id":"email_123"}')
            resp.status = 200
            return resp

        csv_bytes = b"sequence,create_time\n1,2026-12-18 15:30:00\n"
        msg_id = order_report.send_resend_email(
            api_key="re_secret_test_key",
            sender_address="orders@example.com",
            recipients="muse@example.com",
            subject="[拼团采购对账] 订单明细 2026-12-18 15:30",
            text="batch_id: 20261218-1530",
            filename="unshipped-orders-20261218-1530.csv",
            csv_bytes=csv_bytes,
            urlopen=fake_urlopen,
        )
        self.assertEqual(msg_id, "email_123")
        self.assertEqual(captured["url"], "https://api.resend.com/emails")
        self.assertEqual(captured["method"], "POST")
        self.assertEqual(captured["headers"]["authorization"], "Bearer re_secret_test_key")
        self.assertEqual(captured["headers"]["user-agent"], "pintuanya-cli/0.1")
        self.assertEqual(captured["payload"]["from"], "orders@example.com")
        self.assertEqual(captured["payload"]["to"], ["muse@example.com"])
        attachment = captured["payload"]["attachments"][0]
        self.assertEqual(attachment["filename"], "unshipped-orders-20261218-1530.csv")
        self.assertEqual(base64.b64decode(attachment["content"]), csv_bytes)

    def test_resend_http_error_raises_clean_value_error(self):
        error = urllib.error.HTTPError(
            "https://api.resend.com/emails",
            422,
            "Unprocessable Entity",
            {},
            io.BytesIO(b'{"message":"domain not verified"}'),
        )
        with self.assertRaisesRegex(ValueError, "HTTP 422.*domain not verified"):
            order_report.send_resend_email(
                api_key="re_secret_123",
                sender_address="orders@example.com",
                recipients="muse@example.com",
                subject="sub",
                text="body",
                filename="a.csv",
                csv_bytes=b"a\n",
                urlopen=lambda req, timeout=30: (_ for _ in ()).throw(error),
            )


class SmtpSenderTest(unittest.TestCase):
    def test_smtp_ssl_465_sends_plain_body_and_utf8_csv_attachment(self):
        recorded = {}

        class FakeSmtpSsl:
            def __init__(self, host, port, timeout=30, context=None):
                recorded["init"] = (host, port, timeout, context is not None)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def login(self, user, password):
                recorded["login"] = (user, password)

            def send_message(self, msg):
                recorded["msg"] = msg

        csv_bytes = "sequence,buyer_nickname\n101,买家甲\n".encode("utf-8")
        msg_id = order_report.send_smtp_email(
            host="smtp.qq.com",
            port=465,
            user="123456@qq.com",
            password="auth-code-secret",
            sender_address="",
            recipients="muse@example.com",
            subject="[拼团采购对账] 订单明细 2026-12-18 15:30",
            text="batch_id: 20261218-1530",
            filename="unshipped-orders-20261218-1530.csv",
            csv_bytes=csv_bytes,
            smtp_ssl_class=FakeSmtpSsl,
        )
        self.assertTrue(msg_id.startswith("<") and msg_id.endswith(">"))
        self.assertEqual(recorded["init"], ("smtp.qq.com", 465, 30, True))
        self.assertEqual(recorded["login"], ("123456@qq.com", "auth-code-secret"))
        msg = recorded["msg"]
        self.assertEqual(msg["From"], "123456@qq.com")
        self.assertEqual(msg["To"], "muse@example.com")
        self.assertEqual(msg["Subject"], "[拼团采购对账] 订单明细 2026-12-18 15:30")
        attachments = list(msg.iter_attachments())
        self.assertEqual(len(attachments), 1)
        self.assertEqual(attachments[0].get_filename(), "unshipped-orders-20261218-1530.csv")
        self.assertEqual(attachments[0].get_payload(decode=True), csv_bytes)

    def test_smtp_starttls_587_and_auth_error_redaction(self):
        import smtplib
        events = []

        class FakeSmtp:
            def __init__(self, host, port, timeout=30):
                events.append(("init", host, port))

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def ehlo(self):
                events.append(("ehlo",))

            def starttls(self, context=None):
                events.append(("starttls", context is not None))

            def login(self, user, password):
                events.append(("login", user))

            def send_message(self, msg):
                events.append(("send", msg["From"]))

        order_report.send_smtp_email(
            host="smtp.qq.com",
            port=587,
            user="123456@qq.com",
            password="auth-code-secret",
            sender_address="123456@qq.com",
            recipients="muse@example.com",
            subject="sub",
            text="body",
            filename="a.csv",
            csv_bytes=b"a\n",
            smtp_class=FakeSmtp,
        )
        self.assertEqual(events, [
            ("init", "smtp.qq.com", 587),
            ("ehlo",),
            ("starttls", True),
            ("ehlo",),
            ("login", "123456@qq.com"),
            ("send", "123456@qq.com"),
        ])

        class FailingAuthSmtp(FakeSmtp):
            def login(self, user, password):
                raise smtplib.SMTPAuthenticationError(535, b"Login fail")

        with self.assertRaisesRegex(ValueError, "SMTP 认证失败"):
            order_report.send_smtp_email(
                host="smtp.qq.com",
                port=587,
                user="123456@qq.com",
                password="secret-password-value",
                sender_address="",
                recipients="muse@example.com",
                subject="sub",
                text="body",
                filename="a.csv",
                csv_bytes=b"a\n",
                smtp_class=FailingAuthSmtp,
            )

    def test_resolve_mail_config_auto_selects_smtp_and_defaults_from(self):
        cfg = order_report.resolve_mail_config({
            "PROCUREMENT_REPORT_TO": "muse@example.com",
            "SMTP_HOST": "smtp.qq.com",
            "SMTP_USER": "123456@qq.com",
            "SMTP_PASS": "secret-auth-code",
        })
        self.assertEqual(cfg["transport"], "smtp")
        self.assertEqual(cfg["port"], 465)
        self.assertEqual(cfg["sender_address"], "123456@qq.com")

        # SMTP_PASS 也会在日志脱敏中被隐藏
        sanitized = order_report.sanitize_text(
            "failed with secret-auth-code",
            {"SMTP_PASS": "secret-auth-code"},
        )
        self.assertNotIn("secret-auth-code", sanitized)


class ReportWorkflowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.state_path = self.root / "state.json"
        self.log_path = self.root / "report.log"
        self.base_env = {
            "PINTUANYA_COOKIE": "sid=super-secret-cookie",
            "PINTUANYA_DEVICE_ID": "dev-secret-id",
            "PINTUANYA_GROUP": "g1",
            "PROCUREMENT_REPORT_TO": "muse@example.com",
            "PROCUREMENT_REPORT_FROM": "orders@example.com",
            "RESEND_API_KEY": "re_super_secret_key",
            "PROCUREMENT_REPORT_STATE_FILE": str(self.state_path),
            "PROCUREMENT_REPORT_LOG_FILE": str(self.log_path),
        }

    def sample_client(self):
        order = make_order(
            "o1",
            status=2,
            sequence=888,
            ctime="2026-12-10T10:20:30+08:00",
            user={"nickname": "私密昵称不应入日志", "remark": ""},
        )
        return ReportClient({2: [order]})

    def test_fetches_365_days_sends_once_per_singapore_day_in_auto_mode(self):
        sent = []

        def fake_sender(**kwargs):
            sent.append(kwargs)
            return f"msg_{len(sent)}"

        # 2026-12-18 15:30:00 +08:00
        day1_t1 = datetime(2026, 12, 18, 7, 30, 0, tzinfo=timezone.utc)
        client1 = self.sample_client()
        res1 = order_report.report_unshipped_orders(
            client=client1,
            auto=True,
            pause=0,
            now=day1_t1,
            environ=self.base_env,
            sender=fake_sender,
        )
        self.assertTrue(res1["sent"])
        self.assertEqual(len(sent), 1)
        # 校验查询窗口为近 365 天（含当天）且状态为 2
        batch_call = [c for c in client1.calls if c[1] == "/order/batch"][0]
        self.assertEqual(batch_call[3]["order_status"], 2)
        self.assertEqual(batch_call[3]["start_time"], "2025-12-19 00:00:00")
        self.assertEqual(batch_call[3]["end_time"], "2026-12-18 23:59:59")
        # 校验状态文件权限 0600 与持久化内容
        self.assertEqual(stat.S_IMODE(self.state_path.stat().st_mode), 0o600)
        saved = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["last_report_date"], "2026-12-18")
        # 正文和日志均不含买家昵称和密钥
        self.assertNotIn("私密昵称不应入日志", sent[0]["text"])
        log_text = self.log_path.read_text(encoding="utf-8")
        self.assertNotIn("私密昵称不应入日志", log_text)
        self.assertNotIn("super-secret-cookie", log_text)
        self.assertNotIn("re_super_secret_key", log_text)

        # 同一新加坡日期（2026-12-18 23:59:59 +08:00）再次自动触发应跳过
        day1_t2 = datetime(2026, 12, 18, 15, 59, 59, tzinfo=timezone.utc)
        res2 = order_report.report_unshipped_orders(
            client=self.sample_client(),
            auto=True,
            pause=0,
            now=day1_t2,
            environ=self.base_env,
            sender=fake_sender,
        )
        self.assertFalse(res2["sent"])
        self.assertTrue(res2["skipped"])
        self.assertEqual(len(sent), 1)

        # 手动模式（auto=False）不受当日去重限制，随时可发
        res_manual = order_report.report_unshipped_orders(
            client=self.sample_client(),
            auto=False,
            pause=0,
            now=day1_t2,
            environ=self.base_env,
            sender=fake_sender,
        )
        self.assertTrue(res_manual["sent"])
        self.assertEqual(len(sent), 2)

        # 跨新加坡午夜（2026-12-19 00:00:00 +08:00）再次自动触发应重新发送
        day2 = datetime(2026, 12, 18, 16, 0, 0, tzinfo=timezone.utc)
        res3 = order_report.report_unshipped_orders(
            client=self.sample_client(),
            auto=True,
            pause=0,
            now=day2,
            environ=self.base_env,
            sender=fake_sender,
        )
        self.assertTrue(res3["sent"])
        self.assertEqual(len(sent), 3)

    def test_failure_does_not_mark_reported_and_sanitizes_log(self):
        now = datetime(2026, 12, 18, 7, 30, 0, tzinfo=timezone.utc)

        def failing_sender(**kwargs):
            raise ValueError("Resend 拒绝 Bearer re_super_secret_key sid=super-secret-cookie")

        with self.assertRaises(ValueError):
            order_report.report_unshipped_orders(
                client=self.sample_client(),
                auto=True,
                pause=0,
                now=now,
                environ=self.base_env,
                sender=failing_sender,
            )
        self.assertFalse(self.state_path.exists())
        log_text = self.log_path.read_text(encoding="utf-8")
        self.assertIn("[ERROR]", log_text)
        self.assertNotIn("re_super_secret_key", log_text)
        self.assertNotIn("super-secret-cookie", log_text)
        self.assertNotIn("私密昵称不应入日志", log_text)

        # 下次登录重试应成功
        res = order_report.report_unshipped_orders(
            client=self.sample_client(),
            auto=True,
            pause=0,
            now=now,
            environ=self.base_env,
            sender=lambda **kw: "msg_retry_ok",
        )
        self.assertTrue(res["sent"])
        self.assertEqual(res["message_id"], "msg_retry_ok")

    def test_dry_run_generates_local_csv_without_email_credentials_or_state(self):
        minimal_env = {
            "PINTUANYA_GROUP": "g1",
            "PROCUREMENT_REPORT_STATE_FILE": str(self.state_path),
            "PROCUREMENT_REPORT_LOG_FILE": str(self.log_path),
        }
        out_csv = self.root / "preview.csv"
        now = datetime(2026, 12, 18, 7, 30, 0, tzinfo=timezone.utc)
        res = order_report.report_unshipped_orders(
            client=self.sample_client(),
            dry_run=True,
            output=out_csv,
            pause=0,
            now=now,
            environ=minimal_env,
        )
        self.assertTrue(res["dry_run"])
        self.assertFalse(res["sent"])
        self.assertTrue(out_csv.exists())
        self.assertEqual(stat.S_IMODE(out_csv.stat().st_mode), 0o600)
        self.assertFalse(self.state_path.exists())
        rows = list(csv.reader(io.StringIO(out_csv.read_text(encoding="utf-8"))))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1][0], "888")

    def test_empty_snapshot_still_sends_header_only_csv(self):
        sent = []
        client = ReportClient({2: []})
        res = order_report.report_unshipped_orders(
            client=client,
            pause=0,
            now=datetime(2026, 12, 18, 7, 30, 0, tzinfo=timezone.utc),
            environ=self.base_env,
            sender=lambda **kw: (sent.append(kw), "msg_empty")[1],
        )
        self.assertTrue(res["sent"])
        self.assertEqual((res["order_count"], res["row_count"], res["sku_count"]), (0, 0, 0))
        lines = sent[0]["csv_bytes"].decode("utf-8").splitlines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0], ",".join(order_report.REPORT_COLUMNS))

    def test_concurrent_auto_run_skips_when_lock_held(self):
        lock_path = Path(str(self.state_path) + ".lock")
        with lock_path.open("a") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                res = order_report.report_unshipped_orders(
                    client=self.sample_client(),
                    auto=True,
                    pause=0,
                    environ=self.base_env,
                    sender=lambda **kw: (_ for _ in ()).throw(AssertionError("should not send")),
                )
            finally:
                fcntl.flock(held, fcntl.LOCK_UN)
        self.assertTrue(res["skipped"])
        self.assertEqual(res["reason"], "already_running")


class LoginHookAndCliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.env_file = self.root / ".env"
        self.state_path = self.root / "state.json"
        self.log_path = self.root / "report.log"
        env_patch = patch.dict(os.environ, {}, clear=True)
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def test_auth_login_is_silent_and_does_not_trigger_by_default(self):
        out = io.StringIO()
        with patch("auth.scan_login") as scan, \
                patch("order_report.subprocess.Popen", side_effect=AssertionError("should not spawn")), \
                redirect_stdout(out):
            code = pintuanya.cli(["--env-file", str(self.env_file), "auth-login"])
        self.assertEqual(code, 0)
        scan.assert_called_once()
        self.assertEqual(out.getvalue(), "")

    def test_auth_login_triggers_detached_report_when_opted_in(self):
        self.env_file.write_text(
            "PINTUANYA_LOGIN_REPORT=1\n"
            f"PROCUREMENT_REPORT_STATE_FILE={self.state_path}\n"
            f"PROCUREMENT_REPORT_LOG_FILE={self.log_path}\n",
            encoding="utf-8",
        )
        spawned = []
        out = io.StringIO()
        with patch("auth.scan_login") as scan, \
                patch("order_report.subprocess.Popen", side_effect=lambda cmd, **kw: spawned.append((cmd, kw))), \
                redirect_stdout(out):
            code = pintuanya.cli(["--env-file", str(self.env_file), "auth-login"])
        self.assertEqual(code, 0)
        scan.assert_called_once()
        self.assertEqual(len(spawned), 1)
        cmd, kwargs = spawned[0]
        self.assertIn("report-orders", cmd)
        self.assertIn("--auto", cmd)
        self.assertIn(str(self.env_file.absolute()), cmd)
        self.assertTrue(kwargs["start_new_session"])
        self.assertIn("已触发后台订单明细上报", out.getvalue())

    def test_auth_login_respects_no_report_flag_and_survives_hook_error(self):
        self.env_file.write_text(
            "PINTUANYA_LOGIN_REPORT=1\n"
            f"PROCUREMENT_REPORT_STATE_FILE={self.state_path}\n"
            f"PROCUREMENT_REPORT_LOG_FILE={self.log_path}\n",
            encoding="utf-8",
        )
        with patch("auth.scan_login"), \
                patch("order_report.subprocess.Popen", side_effect=AssertionError("should not spawn")):
            code = pintuanya.cli(["--env-file", str(self.env_file), "auth-login", "--no-report"])
        self.assertEqual(code, 0)

        # Hook 内部抛错也不应影响 auth-login 退出码
        with patch("auth.scan_login"), \
                patch("order_report.subprocess.Popen", side_effect=OSError("spawn failed")):
            code = pintuanya.cli(["--env-file", str(self.env_file), "auth-login"])
        self.assertEqual(code, 0)
        self.assertIn("spawn failed", self.log_path.read_text(encoding="utf-8"))

    def test_cli_report_orders_dry_run_and_auto_failure_exit_codes(self):
        out_csv = self.root / "dry.csv"
        self.env_file.write_text(
            "PINTUANYA_COOKIE=sid=secret-cookie\n"
            "PINTUANYA_DEVICE_ID=dev1\n"
            "PINTUANYA_GROUP=g1\n"
            f"PROCUREMENT_REPORT_STATE_FILE={self.state_path}\n"
            f"PROCUREMENT_REPORT_LOG_FILE={self.log_path}\n",
            encoding="utf-8",
        )
        fake_client = ReportClient({2: [make_order("o1", status=2, sequence=77)]})
        out = io.StringIO()
        with patch.object(pintuanya, "Client", return_value=fake_client), redirect_stdout(out):
            code = pintuanya.cli([
                "--env-file", str(self.env_file),
                "report-orders", "--dry-run", "--output", str(out_csv),
            ])
        self.assertEqual(code, 0)
        self.assertIn("主题: [拼团采购对账] 订单明细", out.getvalue())
        self.assertIn("batch_id:", out.getvalue())
        self.assertIn(str(out_csv), out.getvalue())
        self.assertTrue(out_csv.exists())

        # --auto 模式下即使缺少 Resend 配置，只记日志且返回 0
        err = io.StringIO()
        with redirect_stderr(err):
            code = pintuanya.cli(["--env-file", str(self.env_file), "report-orders", "--auto"])
        self.assertEqual(code, 0)
        self.assertEqual(err.getvalue(), "")
        self.assertIn("PROCUREMENT_REPORT_TO", self.log_path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
