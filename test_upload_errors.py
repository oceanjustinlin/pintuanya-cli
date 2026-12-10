import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import catalog
import pintuanya


class UploadErrorsTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'a.png'
        self.path.write_bytes(b'\x89PNG\r\n\x1a\nabc')
        self.client = Mock()
        self.prefix = [{'data': {}}, {'data': {'token': 'scoped-secret', 'key': 'groupon-goods/a.png'}}]

    def upload(self, audit, response=None):
        self.client.request.side_effect = self.prefix + audit
        body = {'key': 'groupon-goods/a.png'} if response is None else response
        with patch('urllib.request.urlopen', return_value=io.BytesIO(json.dumps(body).encode())), patch('time.sleep'):
            return catalog.upload_image(self.client, self.path)

    def test_audit_rejection_preserves_reason_and_stops(self):
        with self.assertRaisesRegex(ValueError, '图片上传不符合规范') as caught:
            self.upload([{'data': {'status': 3, 'error_message': '图片上传不符合规范'}}])
        self.assertIn('status=3', str(caught.exception))
        self.assertIn('image-status', str(caught.exception))
        self.assertEqual(self.client.request.call_count, 3)

    def test_busy_audit_failure_does_not_claim_rate_limit(self):
        with self.assertRaisesRegex(ValueError, '系统繁忙') as caught:
            self.upload([{'data': {'status': 3, 'error_message': '系统繁忙，请稍后再试'}}])
        self.assertIn('不能据此判定', str(caught.exception))

    def test_callback_business_rejection_stops_before_audit(self):
        with self.assertRaisesRegex(ValueError, '图片上传不符合规范'):
            self.upload([], {'code': 4001, 'msg': '图片上传不符合规范'})
        self.assertEqual(self.client.request.call_count, 2)

    def test_callback_error_redacts_credentials(self):
        with patch.dict('os.environ', {'PINTUANYA_COOKIE': 'sid=session-secret'}):
            with self.assertRaises(ValueError) as caught:
                self.upload([], {'error': 'bad scoped-secret sid=session-secret token=extra-secret'})
        message = str(caught.exception)
        for secret in ('scoped-secret', 'session-secret', 'extra-secret'):
            self.assertNotIn(secret, message)

    def test_pending_audit_directs_read_only_recheck(self):
        with self.assertRaises(ValueError) as caught:
            self.upload([{'data': {'status': 1}}] * 10)
        self.assertIn('image-status', str(caught.exception))
        self.assertIn('不要重新上传', str(caught.exception))
        self.assertEqual(sum(c.args[0] == 'POST' for c in self.client.request.call_args_list), 1)

    def test_read_only_status_never_uploads(self):
        self.client.request.side_effect = [{'data': {}}, {'data': {'status': 3, 'error_message': '图片上传不符合规范'}}]
        status = catalog.image_status(self.client, self.path)
        self.assertEqual(status['status'], 3)
        self.assertEqual(status['reason'], '图片上传不符合规范')
        self.assertTrue(all(c.args[0] == 'GET' for c in self.client.request.call_args_list))

    def test_cli_exposes_read_only_status(self):
        with patch.object(pintuanya.Client, 'request', side_effect=[{'data': {}}, {'data': {'status': 3, 'error_message': '图片上传不符合规范'}}]), patch.dict('os.environ', {'PINTUANYA_COOKIE': 'sid=x'}), patch('sys.stdout', new_callable=io.StringIO) as output:
            code = pintuanya.cli(['--no-env-file', 'image-status', str(self.path)])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output.getvalue())['status'], 3)

    def test_audit_failure_is_machine_distinguishable_from_network_failure(self):
        with self.assertRaises(ValueError) as caught:
            self.upload([{'data': {'status': 3, 'error_message': '系统繁忙'}}])
        self.assertIsInstance(caught.exception, catalog.ImageAuditFailed)
        self.assertEqual(caught.exception.status, 3)
        self.assertEqual(caught.exception.reason, '系统繁忙')


class UploadLoopTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.paths = []
        for n in range(4):
            p = Path(self.directory.name) / f'{n}.png'
            p.write_bytes(b'\x89PNG\r\n\x1a\n' + bytes([n]))
            self.paths.append(p)
        self.rejected = catalog.ImageAuditFailed({'status': 3, 'reason': '图片不符合规范', 'digest': 'md5', 'next_step': '检查图片'})

    def test_rejection_tries_modified_image_then_returns_success(self):
        with patch('catalog.upload_image', side_effect=[self.rejected, 'https://img.pintuanya.com/good.png']) as send, patch('time.sleep'), patch('sys.stderr', new_callable=io.StringIO):
            result = catalog.upload_images(Mock(), self.paths[:2])
        self.assertEqual(result, 'https://img.pintuanya.com/good.png')
        self.assertEqual([call.args[1] for call in send.call_args_list], self.paths[:2])

    def test_network_failure_does_not_trigger_content_repair_loop(self):
        with patch('catalog.upload_image', side_effect=ValueError('结果不确定')) as send:
            with self.assertRaisesRegex(ValueError, '结果不确定'):
                catalog.upload_images(Mock(), self.paths)
        self.assertEqual(send.call_count, 1)

    def test_loop_stops_after_three_attempts(self):
        with patch('catalog.upload_image', side_effect=self.rejected) as send, patch('time.sleep'), patch('sys.stderr', new_callable=io.StringIO):
            with self.assertRaises(catalog.ImageAuditFailed):
                catalog.upload_images(Mock(), self.paths)
        self.assertEqual(send.call_count, 3)

    def test_identical_bytes_are_not_reuploaded_as_fallback(self):
        with patch('catalog.upload_image', side_effect=self.rejected) as send, patch('time.sleep'), patch('sys.stderr', new_callable=io.StringIO):
            with self.assertRaises(catalog.ImageAuditFailed):
                catalog.upload_images(Mock(), [self.paths[0], self.paths[0]])
        self.assertEqual(send.call_count, 1)

    def test_success_does_not_upload_remaining_candidates(self):
        with patch('catalog.upload_image', return_value='https://img.pintuanya.com/ok.png') as send:
            catalog.upload_images(Mock(), self.paths)
        self.assertEqual(send.call_count, 1)

    def test_cli_passes_fallbacks_to_loop(self):
        with patch('catalog.upload_images', return_value='https://img.pintuanya.com/ok.png') as loop, patch.dict('os.environ', {'PINTUANYA_COOKIE': 'sid=x'}), patch('sys.stdout', new_callable=io.StringIO):
            code = pintuanya.cli(['--no-env-file', 'upload-image', str(self.paths[0]), '--fallback-image', str(self.paths[1])])
        self.assertEqual(code, 0)
        self.assertEqual(loop.call_args.args[1], self.paths[:2])

    def test_pending_audit_does_not_upload_fallback(self):
        with patch('catalog.upload_image', side_effect=ValueError('图片审核尚未完成')) as send:
            with self.assertRaisesRegex(ValueError, '尚未完成'):
                catalog.upload_images(Mock(), self.paths)
        self.assertEqual(send.call_count, 1)

    def test_single_rejected_image_is_not_retried_unchanged(self):
        with patch('catalog.upload_image', side_effect=self.rejected) as send, patch('sys.stderr', new_callable=io.StringIO):
            with self.assertRaises(catalog.ImageAuditFailed):
                catalog.upload_images(Mock(), self.paths[:1])
        self.assertEqual(send.call_count, 1)

    def test_no_persistent_logs_created_by_loop(self):
        before = set(Path(self.directory.name).iterdir())
        with patch('catalog.upload_image', side_effect=[self.rejected, 'https://img.pintuanya.com/good.png']), patch('time.sleep'), patch('sys.stderr', new_callable=io.StringIO):
            catalog.upload_images(Mock(), self.paths[:2])
        self.assertEqual(set(Path(self.directory.name).iterdir()), before)
