"""Daily shop rotation. Private settings and receipts live under data/rotation."""
import argparse
import calendar
import csv
from datetime import date, datetime, timedelta
import fcntl
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

import auth_config
import order_report
import orders
import pintuanya as cli

ROOT = Path(__file__).resolve().parent
DATA = ROOT / 'data' / 'rotation'
NEW = '●NEW'
SALE = 'SALE 海外折扣'
ARCHIVE = 'ARCHIVE 历史归档'
SPECIAL = {'专拍补款', 'SPACYRECORDS侧标随胶发'}
SIGNED = 'SIGNED 签名版'
LIMITED = 'EXCLUSIVE 限量独占'
MEDIA = 'CD / Cassette'


def load(path, default=None):
    if not path.exists() and default is not None:
        return default
    return json.loads(path.read_text(encoding='utf-8'))


def save(path, obj):
    order_report.save_state(path, obj)


def day():
    return datetime.now(orders.CHINA).date()


def due(start, months):
    start = date.fromisoformat(start)
    year, month = divmod(start.month - 1 + months, 12)
    year += start.year
    month += 1
    return date(year, month, min(start.day, calendar.monthrange(year, month)[1]))


def login_hook(config, delay=0):
    """Only the explicitly enabled checkout and its default login file."""
    try:
        if getattr(config, 'path', None) != auth_config.DEFAULT_ENV or not (DATA / 'enabled').is_file():
            return
        subprocess.Popen([sys.executable, str(Path(__file__).resolve()), '--auto',
                          '--delay', str(delay)], cwd=ROOT, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         close_fds=True, start_new_session=True)
        print('已唤起商品轮转检查，结果见 data/rotation/latest.json')
    except OSError:
        print('商品轮转未启动，请查看定时任务', file=sys.stderr)


def record_event(group, uid, kind, token, sku_ids=()):
    # Separate idempotent files prevent a concurrent daily scan losing an event.
    if not uid or not (DATA / 'enabled').is_file():
        return
    try:
        if group != load(DATA / 'settings.json')['group']:
            return
        path = DATA / 'events' / (cli.digest([group, uid, kind, token]) + '.json')
        if not path.exists():
            save(path, dict(uid=uid, kind=kind, date=day().isoformat(), sku_ids=list(sku_ids)))
    except (OSError, KeyError, ValueError):
        print('轮转日期未记录，请检查 data/rotation', file=sys.stderr)


def category_for(item, record):
    if record.get('home') == MEDIA:
        return MEDIA
    variants = [' '.join(v['value'] for v in s.get('sku_info_list') or [])
                for s in item['sku_list'] if not s['is_freeze']]
    if not variants:
        return record.get('home')
    # A historical title can still advertise a frozen pressing.
    text = ' '.join(variants)
    if not text.strip() or len(variants) == len(item['sku_list']):
        text = item['title'] + ' ' + text
    if re.search(r'(?i)\b(?:\d*cd|cassette)\b|磁带', text) and not re.search(
            r'(?i)\b(?:\d*lp|vinyl|splatter)\b|黑胶|[+＋] *cd', text) and len(variants) == 1:
        return MEDIA
    if re.search(r'(?i)\bsigned\b|autograph|签名|带签|定制签|亲签', text):
        return SIGNED
    if re.search(r'(?i)\b(?:exclusive|limited)\b|独占|限量|限定盤|/\s*(?:\d{2,}|\d+k)\b', text):
        return LIMITED
    return record.get('home')


def due_skus(item, record, today):
    skus = cli.sku_items(item)
    targets = []
    for sku in skus:
        if sku['is_freeze']:
            continue
        label = ' '.join(v['value'] for v in sku.get('sku_info_list') or []).strip()
        if not label and len(skus) == 1:
            label = item['title']
        signed = (re.search(r'(?i)\bsigned\b|\bautograph(?:ed)?\b|签名|带签|亲签|定制签', label)
                  and not re.search(r'(?i)未签|无签|不带签|非签|unsigned|not signed|non[- ]signed', label))
        uid = sku['sku_uuid']
        start = record.get('sku_dates', {}).get(uid, record.get('first'))
        if start and due(start, 1 if signed else 6) <= today:
            targets.append(uid)
    return targets


def observe(item, record, today):
    category = item['category_name']
    skus = cli.sku_items(item)
    ids = sorted(s['sku_uuid'] for s in skus)
    active = sorted(s['sku_uuid'] for s in skus if not s['is_freeze'])
    added = set(ids) - set(record.get('skus', ids))
    unlocked = set(active) - set(record.get('active', active))
    stocks = {s['sku_uuid']: s.get('stock') for s in skus}
    restocked = {key for key, n in stocks.items()
                 if n and 0 < (record.get('stocks', {}).get(key) or 0) < n}
    dates = record.setdefault('sku_dates', {})
    events = record.pop('sku_events', {})
    for key in ids:
        if key in events:
            dates[key] = events[key]
        elif key in added | unlocked | restocked:
            dates[key] = today.isoformat()
        elif record.get('first'):
            dates.setdefault(key, record['first'])
    record['stocks'] = stocks
    sources = record.get('lock_sources', {})
    record['lock_sources'] = {
        key: sources.get(key, '外部锁定' if key in record.get('active', []) else '来源未知')
        for key in set(ids) - set(active)}
    if not item['is_offline'] and category == NEW:
        if record.get('offline') or not record.get('new') or added or unlocked or restocked:
            record['new'] = today.isoformat()
            record['restock'] = True
    elif category != NEW:
        record.pop('new', None)
    if category not in SPECIAL | {NEW, ARCHIVE, SALE, SIGNED, LIMITED}:
        record['home'] = category
    if not item['is_offline'] and record.get('offline'):
        record.pop('archive_pending', None)
        record['restock'] = True
        record['review'] = True
    record.update(skus=ids, active=active, offline=item['is_offline'])


def decide(item, record, today):
    category = item['category_name']
    if item['is_offline'] or category in SPECIAL or category == ARCHIVE:
        return None
    first = record.get('first')
    old = first and due(first, 6) <= today
    if category in (NEW, SALE):
        if category == NEW:
            if not record.get('new') or today < date.fromisoformat(record['new']) + timedelta(days=30):
                return None
            if old or (record.get('restock') and not first):
                record['review'] = True
        else:
            end = record.get('sale_end')
            if not end:
                return 'review', '缺活动截止日'
            if today <= date.fromisoformat(end):
                return None
        dest = category_for(item, record)
        if not dest or dest in SPECIAL | {ARCHIVE, SALE, NEW}:
            return 'review', '待补常规分类'
        return 'category', dest
    if record.get('review'):
        return 'review', '补货或人工调整待复核'
    if not first:
        return 'review', '待核上架日期'
    targets = due_skus(item, record, today)
    if not targets and due(first, 12) > today:
        return None
    release = re.search(r'\((20\d\d-\d\d-\d\d)\)', item['title'])
    if (release and release[1] > today.isoformat()) or re.search(
            r'预售|预订|pre[- ]?order', item['title'], re.I):
        return 'review', '预售待核'
    if due(first, 12) <= today:
        return 'offline', ARCHIVE
    if old and len(targets) == len(cli.sku_items(item)):
        return 'lock', ''
    return 'freeze-sku', targets


def inventory(client, group, category=''):
    rows = client.category_goods(group, category)
    items = {x['goods_uuid']: x for x in rows}
    if not items or len(items) != len(rows) or any(
            not u or x['groupon_uuid'] != group or (category and x['category_uuid'] != category)
            for u, x in items.items()):
        raise ValueError('商品清单异常')
    return items


def fingerprint(item, ignore_freeze=False):
    return cli.digest([item['category_uuid'], item['title'], item['is_offline'],
                       sorted((s['sku_uuid'], 0 if ignore_freeze else s['is_freeze'], s['price'], s.get('stock'),
                               s.get('sku_info_list')) for s in cli.sku_items(item))])


def frozen_ids(item):
    return {s['sku_uuid'] for s in cli.sku_items(item) if s['is_freeze'] == 1}


def confirmed(item, sent):
    if 'frozen' not in sent:
        return fingerprint(item) == sent['expected']
    return (fingerprint(item, True) == sent['expected']
            and set(sent['frozen']) <= frozen_ids(item))


def write(client, group, cats, item, action, dest, state):
    uid = item['goods_uuid']
    current = inventory(client, group, item['category_uuid']).get(uid)
    if not current:
        return None
    if (fingerprint(current, True) != fingerprint(item, True)
            or not frozen_ids(item) <= frozen_ids(current)):
        return None
    if action == 'category' and dest != ARCHIVE and frozen_ids(current) != frozen_ids(item):
        return None  # A new manual lock can change the correct destination.
    if action == 'freeze-sku':
        dest[:] = [key for key in dest if key not in frozen_ids(current)]
        if not dest:
            return dict(current, _already_locked=True)
    elif action == 'lock' and all(s['is_freeze'] for s in current['sku_list']):
        return dict(current, _already_locked=True)
    if action == 'freeze-sku':
        from catalog import freeze_sku_body
        target = item['category_uuid']
        body = freeze_sku_body(group, current, dest[0])
        for sku in body['sku_list']:
            if sku['sku_uuid'] in dest:
                sku['is_freeze'] = 1
    elif action == 'category':
        target = cats[dest]
        body = dict(groupon_uuid=group, goods_uuid=uid,
                    source_category_uuid=current['category_uuid'], target_category_uuid=target)
    else:
        target = item['category_uuid']
        op, = cli.prepare([dict(action=action, goods_uuid=uid)], {uid: current})
    expected = dict(current, category_uuid=target)
    if action == 'offline':
        expected['is_offline'] = 1
    if action == 'lock':
        expected['sku_list'] = [dict(s, is_freeze=1) for s in current['sku_list']]
    if action == 'freeze-sku':
        expected['sku_list'] = body['sku_list']
    state['sending'] = dict(uid=uid, action=action, dest=dest)
    state['sending'].update(expected=fingerprint(expected, True), frozen=sorted(frozen_ids(expected)),
                            automatic=sorted(frozen_ids(expected) - frozen_ids(current)))
    save(DATA / 'state.json', state)
    if action == 'category':
        client.request('PUT', '/groupon/goods/category', body=body)
    elif action == 'freeze-sku':
        client.request('PUT', '/groupon/goods', body=body)
    else:
        cli.write_operation(client, group, op, {uid: current})
    time.sleep(1)
    after = inventory(client, group, target)[uid]
    if not confirmed(after, state['sending']):
        raise ValueError('商品写入回查失败')
    mark_automatic(state['items'][uid], state.pop('sending'))
    return after


def mark_automatic(record, sent):
    for key in sent.get('automatic', []):
        record.setdefault('lock_sources', {})[key] = '自动轮转'


def update_records(state, items, today):
    records = state['items']
    events = []
    for path in (DATA / 'events').glob('*.json'):
        event = load(path)
        if event['uid'] in items:
            events.append((event['date'], path, event))
    for stamp, path, event in sorted(events):
        record = records.setdefault(event['uid'], {})
        if event['kind'] == 'create':
            record.update(first=stamp, basis='创建回查')
        else:
            record['restock'] = True
        for key in event.get('sku_ids', []):
            record.setdefault('sku_events', {})[key] = stamp
        record['last_event'] = stamp
    for uid, item in items.items():
        record = records.setdefault(uid, dict(first=today.isoformat(), basis='首次观察'))
        if item['category_name'] != NEW and not item['is_offline']:
            reactivated = (set(record.get('skus', [])) - set(record.get('active', []))) & {
                s['sku_uuid'] for s in cli.sku_items(item) if not s['is_freeze']}
            if reactivated or (record.get('last_event') and record.get('restock')
                               and record.get('first') and due(record['first'], 6) <= today):
                record['review'] = True
        observe(item, record, today)
        stamp = record.pop('last_event', None)
        if stamp and item['category_name'] == NEW:
            record['new'] = stamp
    return [path for _, path, _ in events]


def reconcile(state, items, changes):
    sent = state.pop('sending', None)
    if not sent:
        return
    uid, action = sent['uid'], sent['action']
    item = items[uid]
    record = state['items'][uid]
    if not confirmed(item, sent):
        record['uncertain'] = True
        return
    mark_automatic(record, sent)
    if action == 'offline':
        record['archive_pending'] = True
    else:
        record.pop('archive_pending', None)
    changes.append([item['title'], '回查确认', action, sent['dest']])


def scan(client, group, today, state, report, apply):
    categories = client.categories(group)
    cats = {x['name']: x['category_uuid'] for x in categories}
    items = inventory(client, group)
    if (len(cats) != len(categories) or not cats.get(ARCHIVE) or
            any(cats.get(x['category_name']) != x['category_uuid'] for x in items.values())):
        raise ValueError('分类异常')
    changes, reviews = report['changes'], report['reviews']
    reconcile(state, items, changes)
    events = update_records(state, items, today)
    plan = {}
    for uid, item in items.items():
        record = state['items'][uid]
        if record.get('uncertain'):
            decision = 'review', '写入结果待核'
        elif record.get('archive_pending') and item['is_offline']:
            decision = 'category', ARCHIVE
        else:
            decision = decide(item, record, today)
        if decision:
            plan[uid] = decision
    pending = set()
    checked = None
    if apply:
        save(DATA / 'state.json', state)
        for path in events:
            path.unlink()
    report['count'] = len(items)
    for uid, (action, dest) in plan.items():
        item, record = items[uid], state['items'][uid]
        title = item['title']
        if apply and day() != today:
            raise ValueError('跨日，停止执行旧计划')
        if action in ('lock', 'offline', 'freeze-sku'):
            if checked is None or time.monotonic() - checked > 120:
                rows = orders.fetch_orders(client, group, [1, 2, 101], date(2010, 1, 1), today)
                pending = {line['goods_uuid'] for row in rows for line in row['order_item_list']}
                if None in pending or '' in pending:
                    raise ValueError('订单缺商品标识')
                checked = time.monotonic()
            if uid in pending:
                action, dest = 'review', '有未完成订单'
        if action == 'category' and not cats.get(dest):
            action, dest = 'review', '目标分类不存在'
        if action == 'review':
            reviews.append([title, dest, uid])
            continue
        if apply:
            after = write(client, group, cats, item, action, dest, state)
            if after is None:
                reviews.append([title, '商品已变化', uid])
                continue
            observe(after, record, today)
            if after.get('_already_locked'):
                continue
            if action == 'offline':
                record['archive_pending'] = True
                save(DATA / 'state.json', state)
                moved = write(client, group, cats, after, 'category', ARCHIVE, state)
                if moved is None:
                    changes.append([title, 'offline', item['category_name'], ''])
                    reviews.append([title, '已下架，归档待核', uid])
                    continue
                observe(moved, record, today)
            record.pop('archive_pending', None)
            save(DATA / 'state.json', state)
        if action == 'category' and record.get('review'):
            reviews.append([title, '回常规分类后暂停自动处理', uid])
        if action == 'freeze-sku':
            dest = ' / '.join(' '.join(v['value'] for v in s.get('sku_info_list') or [])
                              or '单规格' for s in item['sku_list'] if s['sku_uuid'] in dest)
        changes.append([title, action, item['category_name'], dest])
    if apply:
        state['done'] = today.isoformat()
        review_key = cli.digest(sorted(reviews))
        report['reviews_changed'] = review_key != state.get('review_key')
        state['review_key'] = review_key
        save(DATA / 'state.json', state)


def notify(report):
    if not report['changes'] and not (report['reviews'] and report['reviews_changed']):
        return '无变更'
    if not order_report.is_login_report_enabled(os.environ):
        return '仅本地回执'
    try:
        config = order_report.resolve_mail_config(os.environ)
        transport = config.pop('transport')
        send = order_report.send_smtp_email if transport == 'smtp' else order_report.send_resend_email
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(['商品', '处理', '原分类', '目标分类'])
        for title, action, source, dest in report['changes']:
            writer.writerow(["'" + title, action, source, dest])
        for title, reason, _ in report['reviews']:
            writer.writerow(["'" + title, reason, '', ''])
        send(**config, subject='拼团商品轮转 ' + report['day'],
             text=f"商品变更 {len(report['changes'])} 件，待复核 {len(report['reviews'])} 件。",
             filename='rotation.csv', csv_bytes=output.getvalue().encode('utf-8-sig'))
        return '已发邮件'
    except Exception:
        return '邮件未发出，见本地回执'


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--auto', action='store_true')
    parser.add_argument('--delay', type=int, default=0)
    args = parser.parse_args()
    os.umask(0o077)
    if args.auto and not (DATA / 'enabled').is_file():
        return 0
    if args.delay:
        time.sleep(args.delay)
        order_lock = Path(str(order_report.resolve_state_path()) + '.lock')
        if order_lock.is_file():
            with order_lock.open('r') as handle:
                fcntl.flock(handle, fcntl.LOCK_SH)
    settings = load(DATA / 'settings.json')
    today = day()
    with (DATA / 'lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        state = load(DATA / 'state.json')
        if state['group'] != settings['group']:
            raise ValueError('轮转店铺不匹配')
        start = date.fromisoformat(settings['start'])
        if args.auto:
            if today < start or state.get('done') == today.isoformat():
                return 0
            if datetime.now(orders.CHINA).hour < 4 and (
                    today == start or state.get('done') == (today - timedelta(days=1)).isoformat()):
                return 0
        report = dict(day=today.isoformat(), changes=[], reviews=[], status='checking')
        try:
            config = auth_config.AuthConfig()
            config.load()
            client = order_report._build_client(config, os.environ)
            client.check()
            report['status'] = 'scanning'
            scan(client, settings['group'], today, state, report, args.auto)
            report['status'] = 'done' if args.auto else 'preview'
            if args.auto:
                report['delivery'] = notify(report)
        except Exception as error:
            report['error'] = type(error).__name__
            expired = isinstance(error, cli.LoginError) or not os.getenv('PINTUANYA_COOKIE')
            report['status'] = 'waiting_login' if expired else 'failed'
        if args.auto and (report['changes'] or report.get('reviews_changed')):
            save(DATA / 'receipts' / (datetime.now(orders.CHINA).strftime('%Y%m%d-%H%M%S') + '.json'), report)
        save(DATA / ('latest.json' if args.auto else 'preview.json'), report)
        print(report['status'], report.get('count'), len(report['changes']), len(report['reviews']))
        return 0 if report['status'] in ('done', 'preview') else 2


if __name__ == '__main__':
    sys.exit(main())
