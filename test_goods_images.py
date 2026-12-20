from copy import deepcopy
import unittest
from unittest.mock import Mock, patch
import catalog
import goods_images
from test_append_variants import existing


class GoodsImagesTest(unittest.TestCase):
    def operation(self):
        c = Mock(); c.categories.return_value = [{'category_uuid': 'new'}]
        c.category_goods.return_value = [existing()]
        return catalog.prepare(c, 'g', [{'action': 'images', 'goods_uuid': 'old',
            'source_category_uuid': 'new', 'images': ['https://example.com/new.png']}])[0]

    def after(self, op):
        item = existing(); item['cover'] = op['body']['cover']
        item['image_list'] = op['body']['image_list']; return item

    def test_plan_preserves_history_and_sku(self):
        op = self.operation()
        self.assertEqual(op['body']['cover'], 'https://example.com/new.png')
        self.assertEqual(op['body']['image_list'], ['https://example.com/new.png', existing()['cover']])
        self.assertEqual(op['body']['sku_list'][0]['cover'], existing()['sku_list'][0]['cover'])
        self.assertEqual(op['body']['sku_list'][0]['sku_uuid'], 'original-sku')

    def test_update_and_resume(self):
        op = self.operation(); c = Mock(); c.category_goods.side_effect = [[existing()], [self.after(op)]]
        state = {}; catalog.execute(c, 'g', op, state, Mock())
        self.assertEqual(state['status'], 'done'); self.assertEqual(c.request.call_args.args, ('PUT', '/groupon/goods'))
        c = Mock(); c.category_goods.return_value = [self.after(op)]
        catalog.execute(c, 'g', op, {'status': 'sending'}, Mock()); c.request.assert_not_called()

    def test_uncertain_update_is_not_repeated(self):
        op = self.operation(); c = Mock(); c.category_goods.return_value = [existing()]
        with self.assertRaises(ValueError): catalog.execute(c, 'g', op, {'status': 'sending'}, Mock())
        c.request.assert_not_called()

    def test_changed_sales_stop_write(self):
        op = self.operation(); changed = existing(); changed['sku_list'][0]['sale'] += 1
        c = Mock(); c.category_goods.return_value = [changed]
        with self.assertRaises(ValueError): catalog.execute(c, 'g', op, {}, Mock())
        c.request.assert_not_called()

    def test_changed_sku_cover_fails_verification(self):
        op = self.operation(); after = self.after(op); after['sku_list'][0]['cover'] = after['cover']
        c = Mock(); c.category_goods.side_effect = [[existing()], [after]]; state = {}
        with self.assertRaises(ValueError): catalog.execute(c, 'g', op, state, Mock())
        self.assertEqual(state['status'], 'sending')

    def test_replace_all_image_fields_and_verify_without_signed_queries(self):
        old_url = 'https://img.pintuanya.com/groupon-goods/old.jpg?token=old'
        new_url = 'https://assets.pintuanya.com/groupon-goods/new.jpg'
        digest = 'a' * 32
        original = {
            'category_uuid': 'new', 'goods_uuid': 'goods', 'title': 'Artist - Album',
            'cover': old_url, 'image_list': [old_url],
            'sku_list': [{'sku_uuid': 'sku', 'cover': old_url, 'price': 26800, 'stock': 2}],
        }
        spec = {'images': [new_url], 'image_digest_list': [digest], 'sku_image_indices': {'sku': 0}}
        before = goods_images.snapshot(original)
        body = goods_images.build('group', original, spec)
        self.assertEqual(body['image_list'], [new_url])
        self.assertEqual(body['sku_list'][0]['cover_digest'], digest)
        self.assertNotIn('token', str(before))

        after = deepcopy(original)
        after.update(cover=new_url + '?token=readback', image_list=[new_url + '?token=readback'])
        after['sku_list'][0]['cover'] = new_url + '?token=readback'
        client = Mock()
        client.category_goods.side_effect = [[original], [after], [after]]
        client.request.return_value = {'data': {'url': new_url + '?token=file', 'digest': digest}}
        op = {'before': before, 'body': body}
        state = {}
        with patch('image_delivery.verify_download') as download:
            goods_images.execute(client, 'group', op, state, Mock())
        download.assert_called_once_with(new_url + '?token=file')
        sent = client.request.call_args.kwargs['body']
        self.assertEqual(sent['cover'], new_url + '?token=file')
        self.assertEqual(sent['sku_list'][0]['stock'], 2)
        self.assertEqual(state['status'], 'done')
        goods_images.execute(client, 'group', op, state, Mock())
        self.assertEqual(client.request.call_count, 2)

        after['sku_list'][0]['price'] = 100
        self.assertFalse(goods_images.matches(after, before, body))
