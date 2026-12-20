import unittest
from unittest.mock import Mock
import pintuanya
import catalog

class CatalogTest(unittest.TestCase):
    def test_create_uses_yuan_and_validates_images(self):
        body = catalog.create_body('g', {'title':'中文红胶','category_uuid':'new','price':'315','images':['https://img.example/red.png']})
        self.assertEqual(body['sku_list'][0]['price'],31500)
        self.assertEqual(body['sku_list'][0]['stock'],0)
        self.assertEqual(body['title'],'中文红胶')
        with self.assertRaises(ValueError):
            catalog.create_body('g',{'title':'a','category_uuid':'new','price':'315','images':['file:///secret']})

    def test_uncertain_create_is_never_repeated(self):
        client=Mock()
        client.request.side_effect=ValueError('timeout')
        client.category_goods.return_value=[]
        state={}
        operation={'action':'create','body':catalog.create_body('g',{'title':'a','category_uuid':'new','price':'315','images':['https://example.com/a.png']})}
        save=Mock()
        with self.assertRaises(ValueError):catalog.execute(client,'g',operation,state,save)
        self.assertEqual(state['status'],'sending')
        client.request.reset_mock()
        with self.assertRaises(ValueError):catalog.execute(client,'g',operation,state,save)
        client.request.assert_not_called()

    def test_resume_recovers_matching_created_goods(self):
        body=catalog.create_body('g',{'title':'a','category_uuid':'new','price':'315','images':['https://example.com/a.png']})
        item=dict(body,goods_uuid='id',is_offline=0)
        client=Mock();client.category_goods.return_value=[item]
        state={'status':'sending'}
        catalog.execute(client,'g',{'action':'create','body':body},state,Mock())
        self.assertEqual(state['status'],'done')
        self.assertEqual(state['goods_uuid'],'id')
        client.request.assert_not_called()

    def test_nonzero_business_error_is_rejected(self):
        import io,json
        from unittest.mock import patch
        response=io.BytesIO(json.dumps({'code':4020,'msg':'操作频繁'}).encode())
        with patch('pintuanya.api_urlopen',return_value=response):
            with self.assertRaises(ValueError):pintuanya.Client('cookie=x').request('POST','/groupon/goods',body={})


class SkuFreezeTest(unittest.TestCase):
    def test_freeze_changes_only_one_sku_and_reconciles_without_resending(self):
        from copy import deepcopy

        before = {
            'goods_uuid': 'item', 'category_uuid': 'new', 'title': 'Album', 'is_offline': 0,
            'sku_list': [
                {'sku_uuid': 'uo', 'is_freeze': 0, 'price': 14500, 'stock': 2, 'sale': 1},
                {'sku_uuid': 'other', 'is_freeze': 0, 'price': 24000, 'stock': 0, 'sale': 0},
                {'sku_uuid': 'frozen', 'is_freeze': 1, 'price': 29800, 'stock': 0, 'sale': 0},
            ],
        }
        client = Mock()
        client.categories.return_value = [{'category_uuid': 'new'}]
        client.inventory.return_value = {'item': before}
        operation, = catalog.prepare(client, 'group', [{
            'action': 'freeze-sku', 'goods_uuid': 'item', 'sku_uuid': 'uo', 'query': 'Album',
        }])
        client.request.side_effect = ValueError('timeout')
        state = {}
        with self.assertRaisesRegex(ValueError, 'timeout'):
            catalog.execute(client, 'group', operation, state, Mock())
        self.assertEqual(state['status'], 'sending')
        self.assertEqual(client.request.call_args.args, ('PUT', '/groupon/goods'))
        body = client.request.call_args.kwargs['body']
        self.assertEqual(body['source_category_uuid'], 'new')
        self.assertEqual([(s['sku_uuid'], s['is_freeze']) for s in body['sku_list']],
                         [('uo', 1), ('other', 0), ('frozen', 1)])
        self.assertEqual(body['sku_list'][0]['stock'], 2)
        self.assertNotIn('sale', body['sku_list'][0])
        after = deepcopy(before)
        after['sku_list'][0]['is_freeze'] = 1
        after['sku_list'][1]['is_freeze'] = 1
        client.inventory.return_value = {'item': after}
        with self.assertRaises(ValueError):
            catalog.execute(client, 'group', operation, state, Mock())
        after['sku_list'][1]['is_freeze'] = 0
        catalog.execute(client, 'group', operation, state, Mock())
        self.assertEqual(state['status'], 'done')
        client.request.assert_called_once()


class UploadTest(unittest.TestCase):
    def test_deduplicated_upload_never_requests_token(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'a.png';p.write_bytes(b'\x89PNG\r\n\x1a\nabc')
            url = 'https://assets.pintuanya.com/groupon-goods/a.png'
            digest = catalog.image_file(p)[2]
            client=Mock();client.request.return_value={'data':{'url':url+'?token=example','digest':digest}}
            with patch('catalog.verify_download') as download:
                self.assertEqual(catalog.upload_image(client,p)['url'],url)
            download.assert_called_once_with(url+'?token=example')
            self.assertEqual(client.request.call_count,1)

    def test_upload_does_not_send_session_cookie_to_storage(self):
        import tempfile,json,io
        from pathlib import Path
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'a.png';p.write_bytes(b'\x89PNG\r\n\x1a\nabc')
            url = 'https://assets.pintuanya.com/groupon-goods/a.png'
            client=Mock();client.request.side_effect=[{'data':{}},{'data':{'token':'scoped-token','key':'groupon-goods/a.png'}},{'data':{'status':2}},
                {'data':{'digest':catalog.image_file(p)[2],'url':url+'?token=example'}}]
            with patch('pintuanya.urllib.request.urlopen',return_value=io.BytesIO(json.dumps({'key':'groupon-goods/a.png'}).encode())) as send, patch('catalog.verify_download') as download:
                self.assertEqual(catalog.upload_image(client,p)['url'],url)
            request=send.call_args.args[0]
            self.assertFalse(request.has_header('Cookie'))
            self.assertIn(b'scoped-token',request.data)
            download.assert_called_once_with(url+'?token=example')

class SortingTest(unittest.TestCase):
    def test_absolute_sort_accepts_only_order_change_from_previous_move(self):
        from copy import deepcopy
        before={'goods_uuid':'id','category_uuid':'new','title':'red','is_offline':0,'sorting':3}
        current=dict(before,sorting=4)
        client=Mock();client.category_goods.side_effect=[[{'goods_uuid':'other'},current],[current,{'goods_uuid':'other'}]]
        state={}
        catalog.execute(client,'g',{'action':'sort','goods_uuid':'id','before':before,'direction':'TOP'},state,Mock())
        self.assertEqual(state['status'],'done')
        self.assertEqual(client.request.call_args.kwargs['body']['direction'],3)

    def test_sort_refuses_changed_product(self):
        before={'goods_uuid':'id','category_uuid':'new','title':'red','is_offline':0,'sorting':3}
        client=Mock();client.category_goods.return_value=[dict(before,title='edited')]
        with self.assertRaises(ValueError):
            catalog.execute(client,'g',{'action':'sort','goods_uuid':'id','before':before,'direction':'TOP'},{},Mock())
        client.request.assert_not_called()

    def test_finished_sort_does_not_move_again_after_later_top(self):
        before={'goods_uuid':'id','category_uuid':'new','title':'red','is_offline':0,'sorting':3}
        client=Mock();client.category_goods.return_value=[{'goods_uuid':'other'},dict(before,sorting=4)]
        catalog.execute(client,'g',{'action':'sort','goods_uuid':'id','before':before,'direction':'TOP'},{'status':'done'},Mock())
        client.request.assert_not_called()

class UploadCallbackTest(unittest.TestCase):
    def test_null_storage_callback_still_requires_successful_audit(self):
        import tempfile,io
        from pathlib import Path
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'a.png';p.write_bytes(b'\x89PNG\r\n\x1a\nabc')
            url = 'https://assets.pintuanya.com/groupon-goods/a.png'
            c=Mock();c.request.side_effect=[{'data':{}},{'data':{'token':'scoped-token','key':'groupon-goods/a.png'}},{'data':{'status':2}},
                {'data':{'digest':catalog.image_file(p)[2],'url':url}}]
            with patch('pintuanya.urllib.request.urlopen',return_value=io.BytesIO(b'null')), patch('catalog.verify_download'):
                self.assertTrue(catalog.upload_image(c,p)['usable'])

class CategoryPaginationTest(unittest.TestCase):
    def test_category_scan_handles_server_page_cap(self):
        from unittest.mock import patch
        c=pintuanya.Client('cookie=x')
        c.request=Mock(side_effect=[{'data':{'total':3,'list':[{'goods_uuid':'1'},{'goods_uuid':'2'}]}}, {'data':{'total':3,'list':[{'goods_uuid':'3'}]}}, {'data':{'total':0,'list':[]}}])
        with patch('pintuanya.time.sleep'):
            self.assertEqual([g['goods_uuid'] for g in c.category_goods('g','cat')],['1','2','3'])
        self.assertEqual([call.kwargs['params']['page'] for call in c.request.call_args_list],[1,2,1])

    def test_truncated_scan_is_not_used_for_duplicate_check(self):
        from unittest.mock import patch
        c=pintuanya.Client('cookie=x')
        c.request=Mock(side_effect=[{'data':{'total':2,'list':[{'goods_uuid':'1'}]}}, {'data':{'total':2,'list':[]}}])
        with patch('pintuanya.time.sleep'):
            with self.assertRaises(ValueError):c.category_goods('g','cat')

if __name__=='__main__':
    unittest.main()

class VariantTest(unittest.TestCase):
    def test_create_two_variants_in_one_goods(self):
        body=catalog.create_body('g',{'title':'Day and Night','category_uuid':'new',
          'images':['https://example.com/red.png','https://example.com/green.png'],
          'variants':[{'name':'Apple Red','price':'315','images':['https://example.com/red.png']},
                      {'name':'Forest Green','price':'315','images':['https://example.com/green.png']}]})
        self.assertEqual(len(body['sku_list']),2)
        self.assertEqual(body['sku_attr_list'],[{'attr_name':'默认规格','attr_value_list':['Apple Red','Forest Green']}])
        self.assertEqual([s['price'] for s in body['sku_list']],[31500,31500])
        item=dict(body,is_offline=0)
        self.assertTrue(catalog.matches(item,body))
        item['sku_list']=[dict(s) for s in body['sku_list']]
        item['sku_list'][1]['price']=31000
        self.assertFalse(catalog.matches(item,body))

    def test_duplicate_variant_names_are_rejected(self):
        with self.assertRaises(ValueError):
            catalog.create_body('g',{'title':'a','category_uuid':'new','images':['https://example.com/a.png'],
             'variants':[{'name':'red','price':'315'},{'name':'red','price':'315'}]})


class StockSkuTest(unittest.TestCase):
    def sample_goods(self, stock=1):
        return {
            'groupon_uuid': 'g',
            'goods_uuid': 'goods-1',
            'category_uuid': 'cat-new',
            'cover': 'https://img.example.com/a.jpg',
            'image_list': ['https://img.example.com/a.jpg'],
            'title': 'Artist - Album',
            'unit': '张',
            'is_freeze': 0,
            'is_offline': 0,
            'is_must_buy': 0,
            'is_free_shipping': 0,
            'limit_purchase': 0,
            'starting_purchase': 0,
            'sku_attr_list': [{'attr_name': '默认规格', 'attr_value_list': ['Limited', 'Standard']}],
            'sku_list': [
                {'sku_uuid': 'sku-1', 'cover': 'https://img.example.com/a.jpg', 'price': 38500,
                 'cost_price': 0, 'stock': stock, 'sku_number': '', 'is_freeze': 0, 'sale': 1, 'status': 3,
                 'sku_info_list': [{'name': '默认规格', 'value': 'Limited'}]},
                {'sku_uuid': 'sku-2', 'cover': 'https://img.example.com/b.jpg', 'price': 28500,
                 'cost_price': 0, 'stock': 0, 'sku_number': '', 'is_freeze': 0, 'sale': 0, 'status': 3,
                 'sku_info_list': [{'name': '默认规格', 'value': 'Standard'}]},
            ],
        }

    def test_stock_delta_plan_apply_and_recovery_without_double_put(self):
        before = self.sample_goods(stock=1)
        after = self.sample_goods(stock=2)
        client = Mock()
        client.categories.return_value = [{'category_uuid': 'cat-new'}]
        client.inventory.return_value = {'goods-1': before}

        ops = catalog.prepare(client, 'g', [
            {'action': 'stock', 'goods_uuid': 'goods-1', 'sku_uuid': 'sku-1', 'query': 'Album', 'delta': 1}
        ])
        self.assertEqual(ops[0]['stock'], 2)
        self.assertEqual([s['stock'] for s in ops[0]['body']['sku_list']], [2, 0])

        # 写入前若快照已变化，拒绝写入
        drifted = self.sample_goods(stock=1)
        drifted['sku_list'][0]['sale'] = 2
        client.inventory.return_value = {'goods-1': drifted}
        state = {}
        with self.assertRaisesRegex(ValueError, '不符'):
            catalog.execute(client, 'g', ops[0], state, lambda: None)
        client.request.assert_not_called()

        # 正常写入 + 回查通过
        client.inventory.side_effect = [{'goods-1': before}, {'goods-1': after}]
        saved = []
        catalog.execute(client, 'g', ops[0], state, lambda: saved.append(state.get('status')))
        client.request.assert_called_once_with('PUT', '/groupon/goods', body=ops[0]['body'])
        self.assertEqual(saved, ['sending', 'done'])

        # 模拟中断后处于 sending 状态：仅回查，不重复 PUT
        client.reset_mock()
        client.inventory.side_effect = [{'goods-1': after}]
        sending_state = {'status': 'sending'}
        catalog.execute(client, 'g', ops[0], sending_state, lambda: None)
        client.request.assert_not_called()
        self.assertEqual(sending_state['status'], 'done')

    def test_stock_validation_rejects_invalid_or_noop(self):
        before = self.sample_goods(stock=1)
        client = Mock()
        client.categories.return_value = [{'category_uuid': 'cat-new'}]
        client.inventory.return_value = {'goods-1': before}

        for bad_spec in (
            {'action': 'stock', 'goods_uuid': 'goods-1', 'sku_uuid': 'sku-1', 'query': 'Album'},
            {'action': 'stock', 'goods_uuid': 'goods-1', 'sku_uuid': 'sku-1', 'query': 'Album', 'stock': 2, 'delta': 1},
            {'action': 'stock', 'goods_uuid': 'goods-1', 'sku_uuid': 'sku-1', 'query': 'Album', 'stock': 1},
            {'action': 'stock', 'goods_uuid': 'goods-1', 'sku_uuid': 'sku-1', 'query': 'Album', 'delta': -2},
            {'action': 'stock', 'goods_uuid': 'goods-1', 'sku_uuid': 'sku-1', 'query': 'Album', 'delta': 0},
        ):
            with self.assertRaises(ValueError, msg=bad_spec):
                catalog.prepare(client, 'g', [bad_spec])

