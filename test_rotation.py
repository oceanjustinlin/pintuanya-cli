from copy import deepcopy
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import rotation as r


TODAY = date(2026, 12, 23)
HOME = 'Rock 摇滚朋克'


def goods(name=HOME):
    return dict(goods_uuid='u', groupon_uuid='g', category_name=name, category_uuid=name,
                title='Artist - Title', is_offline=0,
                sku_list=[dict(sku_uuid='a', is_freeze=0, stock=4, price=100)])


class Shop:
    def __init__(self, item):
        self.item = item
        self.writes = []

    def check(self):
        return 1

    def categories(self, group):
        return [dict(name=n, category_uuid=n) for n in (r.NEW, HOME, r.ARCHIVE)]

    def category_goods(self, group, category):
        if category and category != self.item['category_uuid']:
            return []
        return [deepcopy(self.item)]

    def request(self, method, path, body):
        self.writes.append(path)
        if path.endswith('offline'):
            self.item['is_offline'] = body['is_offline']
        elif path.endswith('category'):
            self.item.update(category_name=body['target_category_uuid'],
                             category_uuid=body['target_category_uuid'])
        else:
            self.item['sku_list'] = body['sku_list']


class RotationTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enter_patch(patch.object(r, 'DATA', Path(tmp.name)))
        self.enter_patch(patch.object(r.time, 'sleep'))
        self.enter_patch(patch.object(r, 'day', return_value=TODAY))
        self.orders = self.enter_patch(patch.object(r.orders, 'fetch_orders', return_value=[]))
        self.state = dict(group='g', items={'u': dict(first='2025-12-23')})
        self.report = dict(changes=[], reviews=[])

    def enter_patch(self, context):
        self.addCleanup(context.stop)
        return context.start()

    def test_calendar_thresholds(self):
        self.assertEqual(r.due('2024-08-31', 6), date(2025, 2, 28))
        self.assertEqual(r.due('2024-02-29', 12), date(2025, 2, 28))
        for first, expected in [('2026-06-24', None), ('2026-06-23', ('lock', '')),
                                ('2025-12-23', ('offline', r.ARCHIVE))]:
            self.assertEqual(r.decide(goods(), dict(first=first), TODAY), expected)

    def test_new_and_restock_hold(self):
        item = goods(r.NEW)
        rec = dict(home=HOME, first='2025-01-01')
        r.observe(item, rec, TODAY)
        item['title'] = 'Edited'
        r.observe(item, rec, TODAY + timedelta(days=29))
        self.assertIsNone(r.decide(item, rec, TODAY + timedelta(days=29)))
        self.assertEqual(r.decide(item, rec, TODAY + timedelta(days=30)), ('category', HOME))
        r.observe(goods(), rec, TODAY + timedelta(days=30))
        self.assertEqual(r.decide(goods(), rec, TODAY + timedelta(days=31))[0], 'review')

    def test_real_date_and_new_sku(self):
        rec = dict(new='2026-12-01')
        item = goods(r.NEW)
        r.observe(item, rec, TODAY)
        self.assertEqual(rec['new'], '2026-12-01')
        item['sku_list'].append(dict(sku_uuid='b', is_freeze=0))
        r.observe(item, rec, TODAY)
        self.assertEqual(rec['new'], str(TODAY))

    def test_only_active_variants(self):
        item = goods(r.NEW)
        item['title'] = 'Exclusive /2001'
        item['sku_list'][0]['sku_info_list'] = [dict(value='splatter + CD')]
        item['sku_list'].append(dict(sku_uuid='b', is_freeze=1, sku_info_list=[dict(value='Signed')]))
        self.assertEqual(r.category_for(item, dict(home=HOME)), HOME)
        self.assertEqual(r.decide(item, dict(new='2026-10-01'), TODAY)[0], 'review')

    def test_special_and_sale(self):
        for name in r.SPECIAL | {r.ARCHIVE}:
            self.assertIsNone(r.decide(goods(name), dict(first='2024-01-01'), TODAY))
        self.assertEqual(r.decide(goods(r.SALE), {}, TODAY)[0], 'review')
        rec = dict(sale_end='2026-12-22', home=HOME)
        self.assertEqual(r.decide(goods(r.SALE), rec, TODAY), ('category', HOME))

    def test_dry_run_and_outstanding_order(self):
        shop = Shop(goods())
        r.scan(shop, 'g', TODAY, self.state, self.report, False)
        self.assertEqual(len(self.report['changes']), 1)
        self.assertFalse((r.DATA / 'state.json').exists())
        self.orders.return_value = [dict(order_item_list=[dict(goods_uuid='u')])]
        r.scan(shop, 'g', TODAY, self.state, self.report, True)
        self.assertEqual(len(self.report['reviews']), 1)
        self.assertFalse(shop.writes)

    def test_offline_then_archive(self):
        shop = Shop(goods())
        r.scan(shop, 'g', TODAY, self.state, self.report, True)
        self.assertEqual(shop.item['is_offline'], 1)
        self.assertEqual(shop.item['category_name'], r.ARCHIVE)
        self.assertEqual(len(shop.writes), 2)

    def test_freeze_then_manual_unfreeze(self):
        shop = Shop(goods())
        self.state['items']['u']['first'] = '2026-06-23'
        r.scan(shop, 'g', TODAY, self.state, self.report, True)
        self.assertEqual(shop.item['sku_list'][0]['is_freeze'], 1)
        shop.item['sku_list'][0]['is_freeze'] = 0
        r.scan(shop, 'g', TODAY, self.state, self.report, True)
        self.assertEqual(len(shop.writes), 1)
        self.assertEqual(len(self.report['reviews']), 1)

    def test_uncertain_request_never_replayed(self):
        shop = Shop(goods())
        with patch.object(shop, 'request', side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                r.scan(shop, 'g', TODAY, self.state, self.report, True)
        r.scan(shop, 'g', TODAY, r.load(r.DATA / 'state.json'), self.report, True)
        self.assertFalse(shop.writes)
        self.assertEqual(self.report['reviews'][0][1], '写入结果待核')

    def test_event_date(self):
        (r.DATA / 'enabled').touch()
        r.save(r.DATA / 'settings.json', dict(group='g'))
        with patch.object(r, 'day', return_value=TODAY):
            r.record_event('g', 'u', 'append-variants', 'plan')
        r.update_records(self.state, {'u': goods(r.NEW)}, TODAY + timedelta(days=4))
        self.assertEqual(self.state['items']['u']['new'], str(TODAY))
        self.assertEqual(self.state['items']['u']['first'], '2025-12-23')

    def test_login_retry_and_daily_dedup(self):
        (r.DATA / 'enabled').touch()
        r.save(r.DATA / 'settings.json', dict(group='g', start='2026-12-01'))
        r.save(r.DATA / 'state.json', self.state)
        shop = Shop(goods())
        self.enter_patch(patch.object(r.sys, 'argv', ['rotation.py', '--auto']))
        self.enter_patch(patch.object(r.auth_config, 'AuthConfig'))
        self.enter_patch(patch.object(r, 'notify', return_value='local'))
        self.enter_patch(patch.object(r.order_report, '_build_client', return_value=shop))
        self.enter_patch(patch('builtins.print'))
        with patch.object(shop, 'check', side_effect=r.cli.LoginError()):
            self.assertEqual(r.main(), 2)
            self.assertEqual(r.load(r.DATA / 'latest.json')['status'], 'waiting_login')
            self.assertFalse(shop.writes)
        self.assertEqual(r.main(), 0)
        with patch.object(shop, 'check') as check:
            self.assertEqual(r.main(), 0)
            check.assert_not_called()
        self.assertEqual(len(shop.writes), 2)

    def test_signed_month_per_variant(self):
        item = goods()
        item['title'] = 'Signed Album'
        item['sku_list'] = [dict(item['sku_list'][0], sku_uuid=k, sku_info_list=[dict(value=v)])
                            for k, v in [('1', '带签'), ('2', 'LP'), ('3', 'Signed Insert'),
                                         ('4', '非签名'), ('5', 'Unsigned')]]
        rec = dict(first='2026-11-23', sku_dates={'3': '2026-12-01'})
        self.assertIsNone(r.decide(item, rec, TODAY - timedelta(days=1)))
        self.assertEqual(r.decide(item, rec, TODAY), ('freeze-sku', ['1']))
        self.assertEqual(r.decide(item, rec, date(2027, 1, 1)), ('freeze-sku', ['1', '3']))
        shop = Shop(item)
        self.state['items']['u'] = rec
        r.scan(shop, 'g', TODAY, self.state, self.report, True)
        self.assertEqual(r.frozen_ids(shop.item), {'1'})
        self.assertEqual(len(shop.writes), 1)

    def test_manual_freeze_between_scan_and_write(self):
        item = goods()
        item['sku_list'] = [dict(item['sku_list'][0], sku_uuid=k) for k in 'abcd']
        shop = Shop(deepcopy(item))
        shop.item['sku_list'][0]['is_freeze'] = 1
        shop.item['sku_list'][2]['is_freeze'] = 1
        targets = ['a', 'b']
        r.write(shop, 'g', {}, item, 'freeze-sku', targets, self.state)
        self.assertEqual(targets, ['b'])
        self.assertEqual(r.frozen_ids(shop.item), {'a', 'b', 'c'})
        r.write(shop, 'g', {}, item, 'freeze-sku', ['a'], self.state)
        self.assertEqual(len(shop.writes), 1)
        shop.item['sku_list'][3]['price'] += 1
        self.assertIsNone(r.write(shop, 'g', {}, item, 'freeze-sku', ['d'], self.state))

    def test_new_signed_sku_date(self):
        item = goods()
        rec = dict(first='2026-09-01')
        r.observe(item, rec, TODAY)
        item['sku_list'].append(dict(sku_uuid='b', is_freeze=0, sku_info_list=[dict(value='签名')]))
        r.observe(item, rec, TODAY)
        self.assertIsNone(r.decide(item, rec, TODAY))
        self.assertEqual(r.decide(item, rec, date(2027, 1, 23)), ('freeze-sku', ['b']))

    def test_only_older_regular_sku_is_frozen(self):
        item = goods()
        item['sku_list'].append(dict(item['sku_list'][0], sku_uuid='b'))
        shop = Shop(item)
        rec = self.state['items']['u'] = dict(first='2026-06-23', sku_dates={'b': '2026-11-01'})
        r.scan(shop, 'g', TODAY, self.state, self.report, True)
        self.assertEqual(r.frozen_ids(shop.item), {'a'})
        self.assertEqual(rec['lock_sources'], {'a': '自动轮转'})
        self.assertEqual(r.decide(item, rec, date(2027, 5, 1)), ('freeze-sku', ['b']))
        self.assertEqual(r.decide(item, rec, date(2027, 6, 23)), ('offline', r.ARCHIVE))

    def test_stock_event_only_resets_affected_variant(self):
        item = goods()
        item['sku_list'].append(dict(item['sku_list'][0], sku_uuid='b'))
        rec = self.state['items']['u'] = dict(first='2026-09-01')
        r.observe(item, rec, TODAY)
        (r.DATA / 'enabled').touch()
        r.save(r.DATA / 'settings.json', dict(group='g'))
        r.record_event('g', 'u', 'stock', 'plan', ['b'])
        r.update_records(self.state, {'u': item}, TODAY + timedelta(days=3))
        self.assertEqual(rec['sku_dates'], {'a': '2026-09-01', 'b': str(TODAY)})
        item['sku_list'][0]['is_freeze'] = 1
        r.observe(item, rec, TODAY + timedelta(days=4))
        self.assertEqual(rec['lock_sources'], {'a': '外部锁定'})
        self.assertEqual(rec['sku_dates']['a'], '2026-09-01')
