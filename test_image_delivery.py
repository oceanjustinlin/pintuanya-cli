from copy import deepcopy
from unittest import TestCase
from unittest.mock import Mock, patch

import catalog
import image_delivery


URL = 'https://assets.pintuanya.com/groupon-goods/a.jpg'
DIGEST = 'a' * 32


class ImageDeliveryTest(TestCase):
    @patch('image_delivery.raw_request')
    def test_cdn_rejects_http_and_non_image_payloads(self, get):
        jpeg = b'\xff\xd8\xffabc\xff\xd9'
        for status, mime, data in (
            (404, 'image/jpeg', jpeg),
            (200, 'text/html', jpeg),
            (200, 'image/jpeg', b'<html>not a photo</html>'),
            (200, 'image/jpeg', jpeg[:-2]),
        ):
            with self.subTest(status=status, mime=mime, data=data), self.assertRaises(ValueError):
                get.return_value = status, {'Content-Type': mime}, data
                image_delivery.verify_download(URL)
        get.return_value = 200, {'Content-Type': 'image/jpeg'}, jpeg
        image_delivery.verify_download(URL)

    def create_operation(self):
        body = catalog.create_body('group', {
            'title': 'Artist - Album', 'category_uuid': 'new',
            'images': [URL], 'image_digest_list': [DIGEST],
            'variants': [{'name': 'Black - LP', 'price': '10'}],
        })
        return {'action': 'create', 'body': body}

    @patch('image_delivery.verify_download', side_effect=ValueError('CDN 404'))
    def test_bad_cdn_blocks_creation_before_sending(self, download):
        client = Mock()
        client.category_goods.return_value = []
        client.request.return_value = {'data': {'url': URL + '?token=file', 'digest': DIGEST}}
        state = {}
        with self.assertRaisesRegex(ValueError, 'CDN 404'):
            catalog.execute(client, 'group', self.create_operation(), state, Mock())
        self.assertEqual(state, {})
        self.assertEqual([call.args[0] for call in client.request.call_args_list], ['GET'])

    def test_bad_create_readback_leaves_sending_and_resume_never_posts(self):
        op = self.create_operation()
        actual = deepcopy(op['body'])
        actual.update(goods_uuid='goods-1', is_offline=0,
                      cover=URL + '?token=readback', image_list=[URL + '?token=readback'])
        actual['sku_list'][0].update(sku_uuid='sku-1', cover=URL + '?token=sku')
        client = Mock()
        client.category_goods.side_effect = [[], [actual], [actual]]
        client.request.return_value = {'data': {'url': URL + '?token=file', 'digest': DIGEST}}
        state = {}
        with patch('image_delivery.verify_download'), patch('catalog.verify_download', side_effect=ValueError('CDN 404')):
            with self.assertRaisesRegex(ValueError, 'CDN 404'):
                catalog.execute(client, 'group', op, state, Mock())
        self.assertEqual(state, {'status': 'sending'})
        self.assertEqual(client.request.call_args.kwargs['body']['sku_list'][0]['cover_digest'], DIGEST)
        with patch('catalog.verify_download') as verified:
            catalog.execute(client, 'group', op, state, Mock())
        self.assertEqual(verified.call_count, 2)
        self.assertEqual(state, {'status': 'done', 'goods_uuid': 'goods-1'})
        self.assertEqual([call.args[0] for call in client.request.call_args_list], ['GET', 'POST'])

    def test_wrong_file_digest_or_legacy_url_is_rejected(self):
        client = Mock()
        for digest, url in [('b' * 32, URL), (DIGEST, URL.replace('assets.', 'img.'))]:
            client.request.return_value = {'data': {'url': url, 'digest': digest}}
            with self.assertRaises(ValueError):
                image_delivery.file_url(client, DIGEST)
