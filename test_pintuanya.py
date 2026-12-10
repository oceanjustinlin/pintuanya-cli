import copy
import csv
import importlib.util
import io
import json
from contextlib import redirect_stdout
import unittest
import tempfile
from unittest.mock import patch
from pathlib import Path

spec = importlib.util.spec_from_file_location("pintuanya", Path(__file__).with_name("pintuanya.py"))
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)

GROUP = "group-1"


def goods():
    return {"goods_uuid": "goods-1", "groupon_uuid": GROUP, "title": "测试黑胶",
            "category_uuid": "category-1", "cover": "cover.jpg", "image_list": ["cover.jpg"],
            "unit": "张", "is_offline": 1, "is_must_buy": 0, "is_free_shipping": 0,
            "sku_list": [{"sku_uuid": "sku-1", "price": 12000, "cost_price": 9000,
                          "stock": 3, "sku_number": "A", "is_freeze": 0}]}


class FakeClient:
    def __init__(self, item):
        self.items = {item["goods_uuid"]: copy.deepcopy(item)}
        self.calls = []

    def inventory(self, group, query=""):
        return copy.deepcopy({uid: item for uid, item in self.items.items() if query in item["title"]})

    def request(self, method, path, *, body=None):
        self.calls.append((method, path, copy.deepcopy(body)))
        item = self.items.get(body.get("goods_uuid"))
        if path.endswith("/batch/price"):
            for sku in self.items["goods-1"]["sku_list"]:
                if sku["sku_uuid"] == body["sku_list"][0]["sku_uuid"]:
                    sku["price"] = body["sku_list"][0]["price"]
        elif path.endswith("/offline"):
            item["is_offline"] = body["is_offline"]
        elif path.endswith("/delete"):
            del self.items[body["goods_uuid"]]
        else:
            item = self.items[body["goods_uuid"]]
            item["sku_list"] = body["sku_list"]


def plan(operations):
    result = {"groupon_uuid": GROUP, "operations": operations}
    result["sha256"] = app.digest(result)
    return result


class CliTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.plan_path = self.directory / "plan.json"
        backup_patch = patch.object(app, "BACKUP_DIR", self.directory / "backups", create=True)
        backup_patch.start()
        self.addCleanup(backup_patch.stop)
        network_patch = patch.object(app, "api_urlopen", side_effect=AssertionError("测试禁止访问真实接口"))
        network_patch.start()
        self.addCleanup(network_patch.stop)
        config_patch = patch('auth_config.DEFAULT_ENV', self.directory / 'missing.env')
        config_patch.start()
        self.addCleanup(config_patch.stop)

    def test_delete_backup_contains_original_goods_before_first_write(self):
        events = []
        class OrderedClient(FakeClient):
            def request(self, method, path, *, body=None):
                backups = list((self_test.directory / "backups").glob("*.json"))
                self_test.assertEqual(len(backups), 1)
                events.append(json.loads(backups[0].read_text(encoding="utf-8")))
                return super().request(method, path, body=body)
        self_test = self
        client = OrderedClient(goods())
        deleted = goods()
        deleted["goods_uuid"] = "goods-2"
        client.items["goods-2"] = deleted
        document = plan(app.prepare([{"action": "publish", "goods_uuid": "goods-1"},
                                     {"action": "delete", "goods_uuid": "goods-2"}], client.items))
        with patch("builtins.input", return_value="DELETE"):
            app.apply(client, document, yes=True, plan_path=self.plan_path)
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0]["goods"], [deleted])
        self.assertEqual(events[0]["version"], 1)
        self.assertEqual(events[0]["groupon_uuid"], GROUP)
        self.assertEqual(events[0]["plan_sha256"], document["sha256"])
        self.assertIn("+00:00", events[0]["created_at"])

    def resumable_batch(self, actions=("publish", "publish", "publish")):
        class InterruptedClient(FakeClient):
            def __init__(self):
                super().__init__(goods())
                self.fail_second = True
                self.attempts = []
                for index in (2, 3):
                    item = goods()
                    item.update(goods_uuid=f"goods-{index}", title=f"黑胶 {index}")
                    self.items[item["goods_uuid"]] = item
            def request(self, method, path, *, body=None):
                self.attempts.append(body["goods_uuid"])
                if body["goods_uuid"] == "goods-2" and self.fail_second:
                    raise ValueError("模拟第 2 项失败")
                return super().request(method, path, body=body)
        client = InterruptedClient()
        rows = [{"action": action, "goods_uuid": f"goods-{index}"}
                for index, action in enumerate(actions, 1)]
        return client, plan(app.prepare(rows, client.items))

    def read_log(self):
        return [json.loads(line) for line in Path(str(self.plan_path) + ".log.jsonl").read_text(encoding="utf-8").splitlines()]

    def test_resume_skips_verified_done_and_confirms_remaining_count(self):
        client, document = self.resumable_batch()
        with self.assertRaisesRegex(ValueError, "已完成 1/3"):
            app.apply(client, document, yes=True, plan_path=self.plan_path)
        records = self.read_log()
        self.assertEqual([(r["index"], r["status"]) for r in records], [(1, "done"), (2, "failed")])
        self.assertEqual(set(records[0]), {"plan_sha256", "index", "action", "goods_uuid", "sku_uuid", "status", "error", "at"})
        client.fail_second = False
        with patch("builtins.input", return_value="APPLY 2") as confirm:
            app.apply(client, document, plan_path=self.plan_path, resume=True)
        self.assertIn("APPLY 2", confirm.call_args.args[0])
        self.assertEqual(client.attempts, ["goods-1", "goods-2", "goods-2", "goods-3"])
        self.assertEqual([(r["index"], r["status"]) for r in self.read_log()],
                         [(1, "done"), (2, "failed"), (2, "done"), (3, "done")])

    def test_repeated_apply_requires_resume_and_changed_plan_is_rejected(self):
        client, document = self.resumable_batch()
        with self.assertRaises(ValueError):
            app.apply(client, document, yes=True, plan_path=self.plan_path)
        attempts = list(client.attempts)
        with self.assertRaisesRegex(ValueError, "--resume"):
            app.apply(client, document, yes=True, plan_path=self.plan_path)
        document["query"] = "黑胶"
        document["sha256"] = app.digest({k: v for k, v in document.items() if k != "sha256"})
        with self.assertRaisesRegex(ValueError, "日志.*计划"):
            app.apply(client, document, yes=True, plan_path=self.plan_path, resume=True)
        self.assertEqual(client.attempts, attempts)

    def test_resume_checks_done_after_and_all_remaining_before_before_any_write(self):
        for changed in ("goods-1", "goods-3"):
            with self.subTest(changed=changed):
                self.plan_path = self.directory / f"{changed}.json"
                client, document = self.resumable_batch()
                with self.assertRaises(ValueError):
                    app.apply(client, document, yes=True, plan_path=self.plan_path)
                client.fail_second = False
                client.items[changed]["is_offline"] = 1 if changed == "goods-1" else 0
                attempts = list(client.attempts)
                with self.assertRaisesRegex(ValueError, "状态"):
                    app.apply(client, document, yes=True, plan_path=self.plan_path, resume=True)
                self.assertEqual(client.attempts, attempts)

    def test_resume_rebacks_up_remaining_deletions_and_still_requires_delete(self):
        client, document = self.resumable_batch(("delete", "delete", "publish"))
        with patch("builtins.input", return_value="DELETE"), self.assertRaises(ValueError):
            app.apply(client, document, yes=True, plan_path=self.plan_path)
        backups = set((self.directory / "backups").glob("*.json"))
        client.fail_second = False
        with patch("builtins.input", side_effect=["APPLY 2", "DELETE"]) as confirm:
            app.apply(client, document, plan_path=self.plan_path, resume=True)
        self.assertEqual(confirm.call_count, 2)
        new_backups = set((self.directory / "backups").glob("*.json")) - backups
        self.assertEqual(len(new_backups), 1)
        backup = json.loads(new_backups.pop().read_text(encoding="utf-8"))
        self.assertEqual([item["goods_uuid"] for item in backup["goods"]], ["goods-2"])
        self.assertNotIn("goods-1", client.items)

    def test_resume_all_done_verifies_state_without_confirmation_or_writes(self):
        client = FakeClient(goods())
        document = plan(app.prepare([{"action": "lock", "goods_uuid": "goods-1"}], client.items))
        app.apply(client, document, yes=True, plan_path=self.plan_path)
        with patch("builtins.input") as confirm:
            app.apply(client, document, plan_path=self.plan_path, resume=True)
        confirm.assert_not_called()
        self.assertEqual(len(client.calls), 1)

    def test_missing_or_malformed_resume_log_prevents_writes(self):
        client = FakeClient(goods())
        document = plan(app.prepare([{"action": "publish", "goods_uuid": "goods-1"}], client.items))
        with self.assertRaisesRegex(ValueError, "日志"):
            app.apply(client, document, yes=True, plan_path=self.plan_path, resume=True)
        log_path = Path(str(self.plan_path) + ".log.jsonl")
        for raw in ('{"incomplete":', '{}\n', '[]\n'):
            log_path.write_text(raw, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "日志"):
                app.apply(client, document, yes=True, plan_path=self.plan_path, resume=True)
        self.assertEqual(client.calls, [])

    def test_unwritable_log_prevents_writes(self):
        client = FakeClient(goods())
        document = plan(app.prepare([{"action": "publish", "goods_uuid": "goods-1"}], client.items))
        with patch.object(Path, "open", side_effect=PermissionError("不可写")):
            with self.assertRaisesRegex(ValueError, "日志"):
                app.apply(client, document, yes=True, plan_path=self.plan_path)
        self.assertEqual(client.calls, [])

    def test_successful_write_with_failed_verification_is_not_automatically_retried(self):
        client = FakeClient(goods())
        document = plan(app.prepare([{"action": "publish", "goods_uuid": "goods-1"}], client.items))
        original_inventory = client.inventory
        with patch.object(client, "inventory", side_effect=[original_inventory(GROUP), ValueError("回查网络中断")]):
            with self.assertRaises(ValueError):
                app.apply(client, document, yes=True, plan_path=self.plan_path)
        self.assertEqual(self.read_log()[0]["status"], "failed")
        app.apply(client, document, yes=True, plan_path=self.plan_path, resume=True)
        self.assertEqual(len(client.calls), 1)
        self.assertTrue(self.read_log()[-1]["reconciled"])

    def test_resume_reconciles_write_that_applied_before_response_error(self):
        for error in (ValueError("响应丢失"), KeyboardInterrupt()):
            with self.subTest(error=type(error).__name__):
                self.plan_path = self.directory / f"{type(error).__name__}.json"
                client = FakeClient(goods())
                document = plan(app.prepare([{"action": "publish", "goods_uuid": "goods-1"}], client.items))
                original_request = client.request
                def applied_then_error(method, path, *, body=None):
                    original_request(method, path, body=body)
                    raise error
                with patch.object(client, "request", side_effect=applied_then_error):
                    with self.assertRaises(ValueError):
                        app.apply(client, document, yes=True, plan_path=self.plan_path)
                output = io.StringIO()
                with redirect_stdout(output):
                    app.apply(client, document, yes=True, plan_path=self.plan_path, resume=True)
                self.assertEqual(len(client.calls), 1)
                self.assertEqual([(r["status"], r.get("reconciled", False)) for r in self.read_log()],
                                 [("failed", False), ("done", True)])
                self.assertIn("第 1 项续跑时确认已生效", output.getvalue())
                self.assertIn("全部项目已完成并回查通过", output.getvalue())
                app.apply(client, document, yes=True, plan_path=self.plan_path, resume=True)
                self.assertEqual(len(self.read_log()), 2)

    def test_resume_reconciles_first_unlogged_item_but_rejects_later_after_state(self):
        client, document = self.resumable_batch()
        client.fail_second = False
        log_path = Path(str(self.plan_path) + ".log.jsonl")
        log_path.touch()
        client.items["goods-1"]["is_offline"] = 0
        client.items["goods-2"]["is_offline"] = 0
        with self.assertRaisesRegex(ValueError, "后台状态已变化"):
            app.apply(client, document, yes=True, plan_path=self.plan_path, resume=True)
        self.assertEqual(client.attempts, [])
        self.assertEqual(log_path.read_text(), "")
        client.items["goods-2"]["is_offline"] = 1
        original_request = client.request
        def checked_request(method, path, *, body=None):
            self.assertTrue(self.read_log()[0]["reconciled"])
            return original_request(method, path, body=body)
        with patch.object(client, "request", side_effect=checked_request):
            app.apply(client, document, yes=True, plan_path=self.plan_path, resume=True)
        self.assertEqual(client.attempts, ["goods-2", "goods-3"])
        self.assertEqual([r["index"] for r in self.read_log()], [1, 2, 3])

    def test_resume_reconciles_first_pending_after_completed_prefix(self):
        client, document = self.resumable_batch()
        with self.assertRaises(ValueError):
            app.apply(client, document, yes=True, plan_path=self.plan_path)
        client.items["goods-2"]["is_offline"] = 0
        client.fail_second = False
        app.apply(client, document, yes=True, plan_path=self.plan_path, resume=True)
        self.assertEqual(client.attempts, ["goods-1", "goods-2", "goods-3"])
        self.assertEqual([(r["index"], r.get("reconciled", False)) for r in self.read_log()],
                         [(1, False), (2, False), (2, True), (3, False)])

    def test_resume_rejects_first_pending_price_in_third_state(self):
        client = FakeClient(goods())
        document = plan(app.prepare([{"action": "price", "goods_uuid": "goods-1", "sku_uuid": "sku-1",
                                     "price": "125.00"}], client.items))
        Path(str(self.plan_path) + ".log.jsonl").touch()
        client.items["goods-1"]["sku_list"][0]["price"] = 13000
        with self.assertRaisesRegex(ValueError, "后台状态已变化"):
            app.apply(client, document, yes=True, plan_path=self.plan_path, resume=True)
        self.assertEqual(client.calls, [])

    def test_resume_reconciles_delete_before_backing_up_remaining_goods(self):
        client, document = self.resumable_batch(("delete", "delete", "publish"))
        original_request = client.request
        def deleted_then_error(method, path, *, body=None):
            original_request(method, path, body=body)
            raise ValueError("删除后响应丢失")
        with patch.object(client, "request", side_effect=deleted_then_error), patch("builtins.input", return_value="DELETE"):
            with self.assertRaises(ValueError):
                app.apply(client, document, yes=True, plan_path=self.plan_path)
        self.assertNotIn("goods-1", client.items)
        backups = set((self.directory / "backups").glob("*.json"))
        client.fail_second = False
        def checked_request(method, path, *, body=None):
            new_backups = set((self.directory / "backups").glob("*.json")) - backups
            self.assertEqual(len(new_backups), 1)
            backup = json.loads(next(iter(new_backups)).read_text(encoding="utf-8"))
            self.assertEqual([item["goods_uuid"] for item in backup["goods"]], ["goods-2"])
            self.assertTrue(self.read_log()[-1].get("reconciled") or body["goods_uuid"] == "goods-3")
            return original_request(method, path, body=body)
        with patch.object(client, "request", side_effect=checked_request), patch("builtins.input", return_value="DELETE"):
            app.apply(client, document, yes=True, plan_path=self.plan_path, resume=True)
        self.assertEqual(client.attempts, ["goods-1", "goods-2", "goods-3"])

    def test_failed_only_log_requires_resume_and_before_state_can_retry(self):
        client = FakeClient(goods())
        document = plan(app.prepare([{"action": "publish", "goods_uuid": "goods-1"}], client.items))
        with patch.object(client, "request", side_effect=ValueError("发送前失败")):
            with self.assertRaises(ValueError):
                app.apply(client, document, yes=True, plan_path=self.plan_path)
        with self.assertRaisesRegex(ValueError, "--resume"):
            app.apply(client, document, yes=True, plan_path=self.plan_path)
        self.assertEqual(client.calls, [])
        app.apply(client, document, yes=True, plan_path=self.plan_path, resume=True)
        self.assertEqual(len(client.calls), 1)
        self.assertNotIn("reconciled", self.read_log()[-1])

    def test_fresh_apply_does_not_reconcile_after_state(self):
        client = FakeClient(goods())
        document = plan(app.prepare([{"action": "publish", "goods_uuid": "goods-1"}], client.items))
        client.items["goods-1"]["is_offline"] = 0
        with self.assertRaisesRegex(ValueError, "后台状态已变化"):
            app.apply(client, document, yes=True, plan_path=self.plan_path)
        self.assertEqual(client.calls, [])

    def test_reconciliation_log_failure_prevents_remaining_writes(self):
        client, document = self.resumable_batch()
        Path(str(self.plan_path) + ".log.jsonl").touch()
        client.items["goods-1"]["is_offline"] = 0
        with patch.object(app.os, "fsync", side_effect=[None, OSError("磁盘满")]):
            with self.assertRaisesRegex(ValueError, "日志"):
                app.apply(client, document, yes=True, plan_path=self.plan_path, resume=True)
        self.assertEqual(client.attempts, [])

    def test_queried_resume_rejects_delete_still_present_outside_query(self):
        for previously_done in (False, True):
            with self.subTest(previously_done=previously_done):
                self.plan_path = self.directory / f"delete-{previously_done}.json"
                client = FakeClient(goods())
                document = plan(app.prepare([{"action": "delete", "goods_uuid": "goods-1"}], client.items))
                document["query"] = "测试黑胶"
                document["sha256"] = app.digest({k: v for k, v in document.items() if k != "sha256"})
                with patch("builtins.input", return_value="DELETE"):
                    if previously_done:
                        app.apply(client, document, yes=True, plan_path=self.plan_path)
                    else:
                        with patch.object(client, "request", side_effect=ValueError("发送前失败")), self.assertRaises(ValueError):
                            app.apply(client, document, yes=True, plan_path=self.plan_path)
                item = goods()
                item["title"] = "已改名商品"
                client.items["goods-1"] = item
                calls, records = len(client.calls), self.read_log()
                with patch("builtins.input", return_value="DELETE"), self.assertRaisesRegex(ValueError, "状态"):
                    app.apply(client, document, yes=True, plan_path=self.plan_path, resume=True)
                self.assertEqual(len(client.calls), calls)
                self.assertEqual(self.read_log(), records)

    def test_queried_resume_confirms_deleted_uuid_using_full_inventory(self):
        client = FakeClient(goods())
        document = plan(app.prepare([{"action": "delete", "goods_uuid": "goods-1"}], client.items))
        document["query"] = "测试黑胶"
        document["sha256"] = app.digest({k: v for k, v in document.items() if k != "sha256"})
        Path(str(self.plan_path) + ".log.jsonl").touch()
        client.items.clear()
        with patch.object(client, "inventory", wraps=client.inventory) as inventory, patch("builtins.input", return_value="DELETE"):
            app.apply(client, document, yes=True, plan_path=self.plan_path, resume=True)
        self.assertEqual(inventory.call_args_list, [unittest.mock.call(GROUP, query="测试黑胶"), unittest.mock.call(GROUP)])
        self.assertEqual(client.calls, [])
        self.assertTrue(self.read_log()[0]["reconciled"])
        self.assertFalse((self.directory / "backups").exists())

    def test_log_errors_do_not_include_cookie(self):
        client = FakeClient(goods())
        document = plan(app.prepare([{"action": "publish", "goods_uuid": "goods-1"}], client.items))
        with patch.dict(app.os.environ, {"PINTUANYA_COOKIE": "secret-cookie"}), patch.object(client, "request", side_effect=ValueError("请求失败 secret-cookie")):
            with self.assertRaises(ValueError):
                app.apply(client, document, yes=True, plan_path=self.plan_path)
        self.assertNotIn("secret-cookie", json.dumps(self.read_log()))

    def test_incomplete_log_line_is_rejected_even_when_json_is_valid(self):
        client, document = self.resumable_batch()
        with self.assertRaises(ValueError):
            app.apply(client, document, yes=True, plan_path=self.plan_path)
        log_path = Path(str(self.plan_path) + ".log.jsonl")
        log_path.write_text(log_path.read_text(encoding="utf-8").rstrip("\n"), encoding="utf-8")
        attempts = list(client.attempts)
        with self.assertRaisesRegex(ValueError, "日志"):
            app.apply(client, document, yes=True, plan_path=self.plan_path, resume=True)
        self.assertEqual(client.attempts, attempts)

    def test_cli_apply_resume_uses_plan_path_log(self):
        client, document = self.resumable_batch()
        self.plan_path.write_text(json.dumps(document), encoding="utf-8")
        with patch.object(app, "Client", return_value=client), patch("sys.stderr", io.StringIO()):
            self.assertEqual(app.cli(["apply", str(self.plan_path), "--yes"]), 1)
            client.fail_second = False
            self.assertEqual(app.cli(["apply", str(self.plan_path), "--resume", "--yes"]), 0)
        self.assertEqual(self.read_log()[-1]["index"], 3)

    def test_resume_handles_two_prices_on_one_goods_by_original_index(self):
        class TwoSkuClient(FakeClient):
            def request(self, method, path, *, body=None):
                if body["sku_list"][0]["sku_uuid"] == "sku-2" and self.fail_second:
                    raise ValueError("SKU 2 失败")
                return super().request(method, path, body=body)
        item = goods()
        item["sku_list"].append(dict(item["sku_list"][0], sku_uuid="sku-2"))
        client = TwoSkuClient(item)
        client.fail_second = True
        rows = [{"action": "price", "goods_uuid": "goods-1", "sku_uuid": sku, "price": "125.00"}
                for sku in ("sku-1", "sku-2")]
        document = plan(app.prepare(rows, client.items))
        with self.assertRaises(ValueError):
            app.apply(client, document, yes=True, plan_path=self.plan_path)
        client.fail_second = False
        app.apply(client, document, yes=True, plan_path=self.plan_path, resume=True)
        self.assertEqual([call[2]["sku_list"][0]["sku_uuid"] for call in client.calls], ["sku-1", "sku-2"])

    def test_log_persistence_failure_stops_later_operations(self):
        client, document = self.resumable_batch()
        client.fail_second = False
        with patch.object(app.os, "fsync", side_effect=[None, OSError("磁盘满")]):
            with self.assertRaisesRegex(ValueError, "日志"):
                app.apply(client, document, yes=True, plan_path=self.plan_path)
        self.assertEqual(client.attempts, ["goods-1"])

    def test_log_metadata_or_order_tampering_prevents_writes(self):
        client, document = self.resumable_batch()
        with self.assertRaises(ValueError):
            app.apply(client, document, yes=True, plan_path=self.plan_path)
        records = self.read_log()
        attempts = list(client.attempts)
        log_path = Path(str(self.plan_path) + ".log.jsonl")
        for field, value in (("index", 0), ("index", True), ("index", 3),
                             ("goods_uuid", "wrong"), ("sku_uuid", "wrong"),
                             ("action", "delete"), ("status", "unknown")):
            with self.subTest(field=field, value=value):
                changed = copy.deepcopy(records)
                changed[0][field] = value
                log_path.write_text("".join(json.dumps(record) + "\n" for record in changed), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "日志"):
                    app.apply(client, document, yes=True, plan_path=self.plan_path, resume=True)
                self.assertEqual(client.attempts, attempts)

    def test_no_delete_does_not_create_backup(self):
        client = FakeClient(goods())
        document = plan(app.prepare([{"action": "publish", "goods_uuid": "goods-1"}], client.items))
        app.apply(client, document, yes=True, plan_path=self.plan_path)
        self.assertFalse((self.directory / "backups").exists())

    def test_backup_failure_prevents_all_writes(self):
        client = FakeClient(goods())
        document = plan(app.prepare([{"action": "delete", "goods_uuid": "goods-1"}], client.items))
        with patch("builtins.input", return_value="DELETE"), patch.object(Path, "open", side_effect=PermissionError("不可写")):
            with self.assertRaisesRegex(ValueError, "备份"):
                app.apply(client, document, yes=True, plan_path=self.plan_path)
        self.assertEqual(client.calls, [])

    def test_targeted_verification_request_count_is_independent_of_inventory_size(self):
        class PagedClient(app.Client):
            def __init__(self, count):
                self.items, self.reads, self.calls = {}, [], []
                for index in range(count):
                    item = goods()
                    item.update(goods_uuid=f"goods-{index}", title=f"黑胶 {index:04d}")
                    self.items[item["goods_uuid"]] = item
            def request(self, method, path, *, params=None, body=None):
                if method == "GET":
                    self.reads.append((len(self.calls), params["query"]))
                    items = [item for item in self.items.values()
                             if item["is_offline"] == params["is_offline"] and params["query"] in item["title"]]
                    start = (params["page"] - 1) * params["size"]
                    return {"data": {"list": copy.deepcopy(items[start:start + params["size"]]), "total": len(items)}}
                return FakeClient.request(self, method, path, body=body)
        counts = []
        for size in (3, 350):
            client = PagedClient(size)
            document = plan(app.prepare([{"action": "lock", "goods_uuid": "goods-0"},
                                         {"action": "lock", "goods_uuid": "goods-1"}], client.items))
            app.apply(client, document, yes=True, plan_path=self.directory / f"{size}.json")
            counts.append(len([read for read in client.reads if read[0] > 0]))
            self.assertEqual(len(client.calls), 2)
            self.assertTrue(all(read[1] for read in client.reads if read[0] > 0))
        self.assertEqual(counts, [4, 4])

    def test_delete_falls_back_to_full_read_when_title_query_misses(self):
        class MissingTitleClient(FakeClient):
            def inventory(self, group, query=""):
                queries.append(query)
                return {} if query else super().inventory(group)
        client, queries = MissingTitleClient(goods()), []
        document = plan(app.prepare([{"action": "delete", "goods_uuid": "goods-1"}], client.items))
        with patch("builtins.input", return_value="DELETE"):
            app.apply(client, document, yes=True, plan_path=self.plan_path)
        self.assertEqual(queries, ["", "测试黑胶", ""])

    def test_delete_fallback_does_not_mistake_query_miss_for_success(self):
        class NoDeleteClient(FakeClient):
            def inventory(self, group, query=""):
                return {} if query else super().inventory(group)
            def request(self, method, path, *, body=None):
                self.calls.append((method, path, body))
        client = NoDeleteClient(goods())
        document = plan(app.prepare([{"action": "delete", "goods_uuid": "goods-1"}], client.items))
        with patch("builtins.input", return_value="DELETE"), self.assertRaisesRegex(ValueError, "回查不一致"):
            app.apply(client, document, yes=True, plan_path=self.plan_path)

    def test_check_success_uses_one_small_request(self):
        class CheckClient(app.Client):
            def request(self, method, path, *, params=None, body=None):
                self_test.assertEqual((method, path, params),
                                      ("GET", "/groupon/batch", {"page": 1, "size": 1}))
                return {"success": True, "data": {"list": [], "total": 7}}
        self_test = self
        output = io.StringIO()
        with patch.object(app, "Client", CheckClient), patch.dict(app.os.environ, {"PINTUANYA_COOKIE": "test"}), redirect_stdout(output):
            self.assertEqual(app.cli(["check"]), 0)
        self.assertIn("登录有效", output.getvalue())
        self.assertIn("7", output.getvalue())

    def test_http_auth_errors_have_exit_code_two_for_all_commands(self):
        for command in (["check"], ["groups"]):
            for code in (401, 403):
                with self.subTest(command=command, code=code):
                    error = app.urllib.error.HTTPError("https://example.invalid", code, "denied", {}, None)
                    with patch.object(app, "api_urlopen", side_effect=error), patch.dict(app.os.environ, {"PINTUANYA_COOKIE": "test"}), patch("sys.stderr", io.StringIO()):
                        self.assertEqual(app.cli(command), 2)

    def rate_limited(self, retry_after=None):
        headers = {"Retry-After": retry_after} if retry_after is not None else {}
        return app.urllib.error.HTTPError("https://example.invalid", 429, "busy", headers, None)

    def test_rate_limited_get_backs_off_and_retries_same_request(self):
        ok = io.BytesIO(json.dumps({"success": True, "data": {"list": [], "total": 0}}).encode())
        with patch.object(app, "api_urlopen", side_effect=[self.rate_limited("7"), self.rate_limited(), ok]) as opened, \
                patch.object(app.time, "sleep") as sleep, patch("sys.stderr", io.StringIO()):
            result = app.Client("test").request("GET", "/groupon/goods/batch", params={"page": 1})
        self.assertTrue(result["success"])
        self.assertEqual(opened.call_count, 3)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [7, 20])

    def test_rate_limited_get_gives_up_after_retry_limit(self):
        with patch.object(app, "api_urlopen", side_effect=self.rate_limited()) as opened, \
                patch.object(app.time, "sleep"), patch("sys.stderr", io.StringIO()):
            with self.assertRaisesRegex(ValueError, "重试仍失败"):
                app.Client("test").request("GET", "/groupon/goods/batch")
        self.assertEqual(opened.call_count, app.RATE_LIMIT_RETRIES + 1)

    def test_rate_limited_write_is_never_resent(self):
        with patch.object(app, "api_urlopen", side_effect=self.rate_limited("1")) as opened, \
                patch.object(app.time, "sleep") as sleep, patch("sys.stderr", io.StringIO()):
            with self.assertRaisesRegex(ValueError, "未自动重发"):
                app.Client("test").request("POST", "/groupon/goods", body={"title": "x"})
        self.assertEqual(opened.call_count, 1)
        sleep.assert_not_called()

    def test_business_login_failures_have_exit_code_two(self):
        for payload in ({"success": False, "message": "请先登录"},
                        {"code": 401, "message": "请先登录"},
                        {"success": 0, "code": 401, "message": "请先登录"},
                        {"message": "登录已过期"},
                        {"success": False, "code": 401},
                        {"success": False, "message": "登录已过期"},
                        {"success": False, "message": "Unauthorized"}):
            with self.subTest(payload=payload):
                with patch.object(app, "api_urlopen", return_value=io.BytesIO(json.dumps(payload).encode())), patch.dict(app.os.environ, {"PINTUANYA_COOKIE": "test"}), patch("sys.stderr", io.StringIO()):
                    self.assertEqual(app.cli(["check"]), 2)

    def test_parameter_and_ordinary_api_errors_have_exit_code_one(self):
        with patch("sys.stderr", io.StringIO()):
            self.assertEqual(app.cli(["unknown"]), 1)
            payload = {"success": False, "message": "商品不存在"}
            with patch.object(app, "api_urlopen", return_value=io.BytesIO(json.dumps(payload).encode())), patch.dict(app.os.environ, {"PINTUANYA_COOKIE": "test"}):
                self.assertEqual(app.cli(["check"]), 1)

    def test_apply_preserves_auth_error_type(self):
        client = FakeClient(goods())
        document = plan(app.prepare([{"action": "publish", "goods_uuid": "goods-1"}], client.inventory(GROUP)))
        with patch.object(client, "request", side_effect=app.LoginError("登录失效")):
            with self.assertRaises(app.LoginError):
                app.apply(client, document, yes=True, plan_path=self.plan_path)

    def run_read_command(self, arguments, items=None):
        items = [goods()] if items is None else items
        class SelectionClient:
            def __init__(self, cookie):
                pass
            def groups(self):
                return [{"groupon_uuid": GROUP, "title": "黑胶"}]
            def inventory(self, group, query=""):
                self_test.assertEqual(group, GROUP)
                queries.append(query)
                return {item["goods_uuid"]: copy.deepcopy(item) for item in items
                        if query in item["title"]}
        self_test, queries = self, []
        output = io.StringIO()
        with patch.object(app, "Client", SelectionClient), redirect_stdout(output):
            app.main(["--group", GROUP] + arguments)
        return output.getvalue(), queries

    def test_list_filters_status_without_changing_raw_json(self):
        offline = goods()
        online = copy.deepcopy(offline)
        online.update(goods_uuid="online", is_offline=0)
        frozen = copy.deepcopy(online)
        frozen["goods_uuid"] = "frozen"
        frozen["sku_list"].append(dict(frozen["sku_list"][0], sku_uuid="sku-2", is_freeze=1))
        items = [offline, online, frozen]
        for status, expected in (("all", items), ("online", [online, frozen]),
                                 ("offline", [offline]), ("frozen", [frozen])):
            with self.subTest(status=status):
                output, _ = self.run_read_command(["list", "--status", status, "--format", "json"], items)
                self.assertEqual(json.loads(output), expected)

    def test_list_defaults_to_readable_table_and_all_statuses(self):
        output, queries = self.run_read_command(["list"])
        self.assertIn("goods_uuid", output)
        self.assertIn("goods-1", output)
        self.assertIn("测试黑胶", output)
        self.assertIn("下架", output)
        self.assertEqual(queries, [""])

    def test_list_query_and_empty_json(self):
        output, queries = self.run_read_command(["list", "--query", "不存在", "--format", "json"])
        self.assertEqual(json.loads(output), [])
        self.assertEqual(queries, ["不存在"])

    def test_export_and_list_csv_share_columns_and_query(self):
        item = goods()
        item["title"] = '测试,黑胶\n"限定"'
        item["sku_list"].append({"sku_uuid": "sku-2", "price": 100, "is_freeze": 1})
        item["sku_list"].append({"sku_uuid": "sku-3", "price": 100, "is_freeze": 0,
                                 "stock": 0, "cost_price": 0, "sku_number": ""})
        expected_header = ["goods_uuid", "title", "is_offline", "sku_uuid", "sku_title", "price",
                           "is_freeze", "category_uuid", "stock", "cost_price", "sku_number"]
        listing, _ = self.run_read_command(["list", "--format", "csv"], [item])
        rows = list(csv.reader(io.StringIO(listing)))
        self.assertEqual(rows[0], expected_header)
        self.assertEqual(rows[1][1], item["title"])
        self.assertEqual(rows[1][7:], ["category-1", "3", "90.00", "A"])
        self.assertEqual(rows[2][7:], ["category-1", "", "", ""])
        self.assertEqual(rows[3][7:], ["category-1", "0", "0.00", ""])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "out.csv"
            _, queries = self.run_read_command(["export", str(path), "--query", "测试"], [item])
            self.assertEqual(queries, ["测试"])
            with path.open(newline="", encoding="utf-8-sig") as handle:
                self.assertEqual(list(csv.reader(handle)), rows)

    def test_list_csv_empty_inventory_has_header(self):
        output, _ = self.run_read_command(["list", "--format", "csv"], [])
        self.assertEqual(len(list(csv.reader(io.StringIO(output)))), 1)

    def test_list_requires_group_before_cookie(self):
        with patch.dict(app.os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, "选择拼团"):
                app.main(["list"])

    def test_get_outputs_original_json_with_chinese_and_indentation(self):
        output, queries = self.run_read_command(["get", "goods-1"])
        self.assertEqual(output, json.dumps(goods(), ensure_ascii=False, indent=2) + "\n")
        self.assertEqual(queries, [""])

    def test_get_reports_missing_exact_uuid(self):
        for uid in ("missing", "goods", "goods-10"):
            with self.subTest(uid=uid):
                with self.assertRaisesRegex(ValueError, "找不到商品"):
                    self.run_read_command(["get", uid])

    def test_get_query_limits_inventory_before_uuid_lookup(self):
        output, queries = self.run_read_command(["get", "goods-1", "--query", "黑胶"])
        self.assertEqual(json.loads(output), goods())
        self.assertEqual(queries, ["黑胶"])
        with self.assertRaisesRegex(ValueError, "找不到商品"):
            self.run_read_command(["get", "goods-1", "--query", "不存在"])

    def test_get_requires_group_before_cookie(self):
        with patch.dict(app.os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, "选择拼团"):
                app.main(["get", "goods-1"])

    def test_inventory_sends_title_query_to_backend(self):
        class ListingClient(app.Client):
            def __init__(self):
                self.queries = []
            def request(self, method, path, *, params=None, body=None):
                self.queries.append(params["query"])
                return {"data": {"list": [], "total": 0}}
        client = ListingClient()
        client.inventory(GROUP, query="Example Album Deluxe Edition")
        self.assertEqual(client.queries, ["Example Album Deluxe Edition"] * 2)

    def test_plan_saves_query_for_targeted_apply(self):
        class SelectionClient:
            queries = []
            def __init__(self, cookie):
                pass
            def groups(self):
                return [{"groupon_uuid": GROUP, "title": "黑胶"}]
            def inventory(self, group, query=""):
                self.queries.append(query)
                return {"goods-1": goods()}
        with tempfile.TemporaryDirectory() as directory:
            csv_path = Path(directory) / "delete.csv"
            plan_path = Path(directory) / "plan.json"
            csv_path.write_text("action,goods_uuid\ndelete,goods-1\n")
            with patch.object(app, "Client", SelectionClient), patch.dict(app.os.environ, {"PINTUANYA_COOKIE": "test"}):
                app.main(["--group", GROUP, "plan", "--query", "测试黑胶", str(csv_path), str(plan_path)])
            self.assertEqual(SelectionClient.queries, ["测试黑胶"])
            self.assertEqual(__import__("json").loads(plan_path.read_text())["query"], "测试黑胶")

    def test_category_lock_plan_selects_class_and_skips_fully_frozen_goods(self):
        class CategoryClient(FakeClient):
            def groups(self):
                return [{"groupon_uuid": GROUP, "title": "黑胶"}]

            def categories(self, group):
                return [{"category_uuid": "category-1", "name": "Target"}]

            def category_goods(self, group, category):
                self_test.assertEqual((group, category), (GROUP, "category-1"))
                return list(self.inventory(group).values())

        self_test = self
        client = CategoryClient(goods())
        frozen = goods()
        frozen["goods_uuid"] = "goods-2"
        frozen["sku_list"][0]["is_freeze"] = 1
        client.items["goods-2"] = frozen
        with patch.object(app, "Client", return_value=client), redirect_stdout(io.StringIO()):
            app.main(["--group", GROUP, "plan-category-lock", "TARGET", str(self.plan_path)])
        document = json.loads(self.plan_path.read_text())
        self.assertEqual(document["category_uuid"], "category-1")
        self.assertEqual([(op["action"], op["goods_uuid"]) for op in document["operations"]],
                         [("lock", "goods-1")])
        with redirect_stdout(io.StringIO()):
            app.apply(client, document, yes=True, plan_path=self.plan_path)
        self.assertEqual(client.items["goods-1"]["sku_list"][0]["is_freeze"], 1)
        self.assertEqual(client.items["goods-1"]["is_offline"], 1)
        self.assertEqual(len(client.calls), 1)

    def test_category_lock_apply_rejects_goods_moved_out_of_category(self):
        class CategoryClient(FakeClient):
            def category_goods(self, group, category):
                return []

        client = CategoryClient(goods())
        document = plan(app.prepare([{"action": "lock", "goods_uuid": "goods-1"}], client.items))
        document.pop("sha256")
        document["category_uuid"] = "category-1"
        document["sha256"] = app.digest(document)
        with redirect_stdout(io.StringIO()), self.assertRaisesRegex(ValueError, "后台状态已变化"):
            app.apply(client, document, yes=True, plan_path=self.plan_path)
        self.assertEqual(client.calls, [])

    def test_apply_uses_saved_query_for_every_inventory_read(self):
        class TargetedClient(FakeClient):
            def __init__(self, item):
                super().__init__(item)
                self.queries = []
            def inventory(self, group, query=""):
                self.queries.append(query)
                return super().inventory(group)
        client = TargetedClient(goods())
        document = plan(app.prepare([{"action": "delete", "goods_uuid": "goods-1"}], client.inventory(GROUP)))
        document["query"] = "测试黑胶"
        document["sha256"] = app.digest({k: v for k, v in document.items() if k != "sha256"})
        with patch("builtins.input", return_value="DELETE"):
            app.apply(client, document, yes=True, plan_path=self.plan_path)
        self.assertEqual(client.queries[1:], ["测试黑胶", "测试黑胶"])

    def test_client_lists_groups_from_backend(self):
        class ListingClient(app.Client):
            def request(self, method, path, *, params=None, body=None):
                self.called = (method, path, params)
                return {"data": {"list": [{"groupon_uuid": "a", "title": "黑胶"}], "total": 1}}
        client = ListingClient("cookie=test")
        self.assertTrue(hasattr(client, "groups"), "group listing API missing")
        self.assertEqual(client.groups()[0]["groupon_uuid"], "a")
        self.assertEqual(client.called[1], "/groupon/batch")

    def test_export_refuses_implicit_group(self):
        class SelectionClient:
            def __init__(self, cookie):
                pass
            def groups(self):
                return [{"groupon_uuid": "a", "title": "黑胶"}]
            def inventory(self, group):
                return {"goods-1": goods()}
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(app, "Client", SelectionClient), patch.dict(app.os.environ, {}, clear=True):
                with self.assertRaisesRegex(ValueError, "选择拼团"):
                    app.main(["export", str(Path(directory) / "out.csv")])

    def test_missing_group_reported_before_missing_cookie(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(app.os.environ, {}, clear=True):
                with self.assertRaisesRegex(ValueError, "选择拼团"):
                    app.main(["export", str(Path(directory) / "out.csv")])

    def test_group_selection_requires_explicit_value(self):
        self.assertTrue(hasattr(app, "resolve_group"), "group selection API missing")
        with self.assertRaisesRegex(ValueError, "选择拼团"):
            app.resolve_group(None, "")

    def test_group_name_must_resolve_uniquely(self):
        self.assertTrue(hasattr(app, "resolve_group"), "group selection API missing")
        class Groups:
            def groups(self):
                return [{"groupon_uuid": "a", "title": "黑胶"},
                        {"groupon_uuid": "b", "title": "黑胶"}]
        with self.assertRaisesRegex(ValueError, "重名"):
            app.resolve_group(Groups(), "黑胶")

    def test_group_uuid_resolves_from_list(self):
        self.assertTrue(hasattr(app, "resolve_group"), "group selection API missing")
        class Groups:
            def groups(self):
                return [{"groupon_uuid": "a", "title": "黑胶"}]
        self.assertEqual(app.resolve_group(Groups(), "a"), "a")

    def test_price_uses_integer_cents_and_verifies(self):
        client = FakeClient(goods())
        ops = app.prepare([{"action": "price", "goods_uuid": "goods-1",
                            "sku_uuid": "sku-1", "price": "125.50"}], client.inventory(GROUP))
        self.assertEqual(ops[0]["after"], 12550)
        app.apply(client, plan(ops), yes=True, plan_path=self.plan_path)
        self.assertEqual(client.calls[0][2]["sku_list"], [{"sku_uuid": "sku-1", "price": 12550}])

    def test_changed_state_prevents_all_writes(self):
        client = FakeClient(goods())
        ops = app.prepare([{"action": "publish", "goods_uuid": "goods-1"}], client.inventory(GROUP))
        client.items["goods-1"]["is_offline"] = 0
        with self.assertRaisesRegex(ValueError, "后台状态已变化"):
            app.apply(client, plan(ops), yes=True, plan_path=self.plan_path)
        self.assertEqual(client.calls, [])

    def test_lock_preserves_other_fields(self):
        item = goods()
        item["category_uuid"] = "category-1"
        item["sku_list"][0].update(stock=2, sale=1, status=3)
        payload = app.lock_payload(item, 1, GROUP)
        self.assertEqual(payload["source_category_uuid"], "category-1")
        self.assertEqual(payload["sku_list"][0]["is_freeze"], 1)
        self.assertEqual(payload["sku_list"][0]["price"], 12000)
        self.assertEqual(payload["sku_list"][0]["stock"], 2)
        self.assertNotIn("sale", payload["sku_list"][0])
        self.assertNotIn("status", payload["sku_list"][0])
        self.assertEqual(item["sku_list"][0]["is_freeze"], 0)

    def test_bad_price_rejected(self):
        for price in ("0", "12.345", "NaN", "-3"):
            with self.assertRaises(ValueError):
                app.cents(price)

    def test_price_and_goods_actions_conflict_in_both_orders(self):
        price = {"action": "price", "goods_uuid": "goods-1", "sku_uuid": "sku-1", "price": "125.00"}
        for action in ("delete", "publish", "lock", "unlock", "offline"):
            for reverse in (False, True):
                with self.subTest(action=action, reverse=reverse):
                    item = goods()
                    item["is_offline"] = 0 if action == "offline" else 1
                    item["sku_list"][0]["is_freeze"] = 1 if action == "unlock" else 0
                    rows = [price, {"action": action, "goods_uuid": "goods-1"}]
                    with self.assertRaisesRegex(ValueError, "冲突"):
                        app.prepare(list(reversed(rows)) if reverse else rows, {"goods-1": item})


if __name__ == "__main__":
    unittest.main()
