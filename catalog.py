"""Catalogue creation, category changes and top/bottom sorting plans."""
from copy import deepcopy
import json
from pathlib import Path
import re
import time
from urllib.parse import urlsplit
from image_delivery import (CDN, LEGACY_CDN, file_url, image_identity, is_current_cdn,
                            resolve_verified, verify_download)


IDENTITY_TTL = 30 * 60  # 计划查重后这段时间内执行，不再重复全量扫描


def identity_fresh(op, now=None):
    checked = op.get('identity_checked_at')
    now = time.time() if now is None else now
    return isinstance(checked, (int, float)) and 0 <= now - checked < IDENTITY_TTL


def create_body(group, spec):
    from pintuanya import cents
    if 'variants' in spec:
        variants = spec['variants']
        if not isinstance(variants, list) or not variants:
            raise ValueError('variants 必须是非空规格数组')
        names = [v.get('name', '').strip() if isinstance(v, dict) else '' for v in variants]
        if not all(names) or len(set(names)) != len(names):
            raise ValueError('规格名称不能为空或重复')
        common = {k:v for k,v in spec.items() if k != 'variants'}
        if any('price' not in v for v in variants):
            raise ValueError('每个规格需要 price（人民币元）')
        common['price'] = variants[0]['price']
        body = create_body(group, common)
        body['sku_list'] = []
        for name, variant in zip(names, variants):
            options = {**common, **{k:v for k,v in variant.items() if k != 'name'}}
            if 'images' in variant and 'image_digest_list' not in variant:
                options.pop('image_digest_list', None)
            one = create_body(group, options)
            sku = one['sku_list'][0]
            sku['sku_info_list'] = [{'name':'默认规格', 'value':name}]
            body['sku_list'].append(sku)
        body['sku_attr_list'] = [{'attr_name':'默认规格', 'attr_value_list':names}]
        return body
    title = spec.get('title', '').strip()
    if 'price' not in spec:
        raise ValueError('创建需要 price（人民币元）')
    images = spec.get('images', [])
    if not title or not spec.get('category_uuid'):
        raise ValueError('创建需要 title 和 category_uuid')
    if not isinstance(images, list) or not images:
        raise ValueError('创建至少需要一张 HTTPS 图片')
    for url in images:
        parsed = urlsplit(url)
        if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError('图片必须是无凭据的 HTTPS URL')
    stock = spec.get('stock', 0)
    if type(stock) is not int or not 0 <= stock <= 100000:
        raise ValueError('stock 必须为 0 至 100000 的整数；0 表示不限')
    if len(images[0]) > 128:
        raise ValueError('SKU 封面 URL 超过后台 128 字符限制，请使用短地址')
    body = {'groupon_uuid': group, 'goods_uuid': '', 'category_uuid': spec['category_uuid'],
            'title': title, 'unit': spec.get('unit', '张'), 'cover': images[0], 'image_list': images,
            'is_must_buy': 0, 'is_free_shipping': 0,
            'sku_list': [{'sku_uuid': '', 'cover': images[0], 'price': cents(str(spec['price'])),
                          'cost_price': 0, 'stock': stock, 'sku_number': '', 'is_freeze': 0}]}
    if 'image_digest_list' in spec:
        digests = spec['image_digest_list']
        if (not isinstance(digests, list) or len(digests) != len(images)
                or any(not isinstance(d, str) or (d and not re.fullmatch('[a-f0-9]{32}', d))
                       for d in digests)):
            raise ValueError('image_digest_list 必须逐张对应图片；外链使用空字符串')
        body.update(image_digest_list=digests, cover_digest=digests[0])
        body['sku_list'][0]['cover_digest'] = digests[0]
    return body


def managed_images(body):
    files = {}
    gallery = body['image_list']
    digests = body.get('image_digest_list', [''] * len(gallery))
    pairs = [*zip(gallery, digests), (body['cover'], body.get('cover_digest', '')),
             *((sku['cover'], sku.get('cover_digest', '')) for sku in body['sku_list'])]
    for url, digest in pairs:
        host = urlsplit(url).hostname
        if host == LEGACY_CDN:
            raise ValueError('旧 CDN 地址不可用于新建；请用 upload-image 或 image-status 取得现行 CDN 地址和摘要')
        if host == CDN:
            if not digest or not is_current_cdn(url) or url != image_identity(url):
                raise ValueError('拼团呀图片需要现行 CDN 无签名路径及对应摘要')
            if url in files and files[url] != digest:
                raise ValueError('同一 CDN 图片使用了不同摘要')
            files[url] = digest
        elif digest:
            raise ValueError('外链图片的摘要必须为空')
    return files


def with_image_urls(body, urls):
    request_body = deepcopy(body)
    request_body['cover'] = urls.get(body['cover'], body['cover'])
    request_body['image_list'] = [urls.get(url, url) for url in body['image_list']]
    for sku in request_body['sku_list']:
        if sku.get('cover'):
            sku['cover'] = urls.get(sku['cover'], sku['cover'])
    return request_body


def matches(item, body):
    from goods_images import snapshot
    item = snapshot(item)
    body = snapshot(body)
    return (all(item.get(k) == body.get(k) for k in ('title','category_uuid','cover','image_list','unit'))
            and all(item.get(k, body[k]) == body[k]
                    for k in ('cover_digest', 'image_digest_list') if k in body)
            and item.get('is_offline') == 0
            and item.get('sku_attr_list') == body.get('sku_attr_list')
            and len(item.get('sku_list') or []) == len(body['sku_list'])
            and all(all(actual.get(k) == expected.get(k)
                        for k in ('price','stock','is_freeze','cover','sku_info_list'))
                    and ('cover_digest' not in expected
                         or actual.get('cover_digest', expected['cover_digest']) == expected['cover_digest'])
                    for actual, expected in zip(item['sku_list'],body['sku_list'])))


def verify_created_images(item, paths=None):
    urls = [item['cover'], *item['image_list'], *(sku['cover'] for sku in item['sku_list'])]
    for url in dict.fromkeys(urls):
        if urlsplit(url or '').hostname == LEGACY_CDN and paths is None:
            raise ValueError('商品已创建，但回查仍使用旧 CDN；请修复原商品图片，不要再次创建')
        if url and is_current_cdn(url) and (paths is None or image_identity(url) in paths):
            verify_download(url)


def freeze_sku_body(group, before, sku_uuid):
    from append_variants import FIELDS, SKU_FIELDS

    skus = before.get('sku_list') or []
    ids = [sku.get('sku_uuid') for sku in skus]
    if not all(ids) or len(set(ids)) != len(ids) or sku_uuid not in ids:
        raise ValueError('商品缺少唯一有效的目标 SKU')
    target = skus[ids.index(sku_uuid)]
    if target.get('is_freeze') != 0:
        raise ValueError('目标 SKU 已冻结或冻结状态异常')
    body = {key: deepcopy(before[key]) for key in FIELDS if key in before}
    body.update(groupon_uuid=group, source_category_uuid=before['category_uuid'])
    if 'sku_attr_list' in before:
        body['sku_attr_list'] = deepcopy(before['sku_attr_list'])
    body['sku_list'] = [{key: deepcopy(sku[key]) for key in SKU_FIELDS if key in sku} for sku in skus]
    body['sku_list'][ids.index(sku_uuid)]['is_freeze'] = 1
    return body


def execute_freeze_sku(client, group, op, state, save):
    uid = op['goods_uuid']
    before = op['before']
    current = client.inventory(group, query=op['query']).get(uid)
    if not state.get('status'):
        if current != before:
            raise ValueError('商品或销售状态与冻结计划不符，停止写入')
        state['status'] = 'sending'
        save()
        client.request('PUT', '/groupon/goods', body=op['body'])
        current = client.inventory(group, query=op['query']).get(uid)
    expected = deepcopy(before)
    target = next(sku for sku in expected['sku_list'] if sku['sku_uuid'] == op['sku_uuid'])
    target['is_freeze'] = 1
    if current != expected:
        raise ValueError('SKU 冻结结果不符或已变化；保留状态，仅回查，不重复提交')
    state['status'] = 'done'
    save()


def stock_sku_body(group, before, sku_uuid, target_stock):
    from append_variants import FIELDS, SKU_FIELDS

    if type(target_stock) is not int or not 0 <= target_stock <= 100000:
        raise ValueError('stock 必须为 0 至 100000 的整数；0 表示不限')
    skus = before.get('sku_list') or []
    ids = [sku.get('sku_uuid') for sku in skus]
    if not all(ids) or len(set(ids)) != len(ids) or sku_uuid not in ids:
        raise ValueError('商品缺少唯一有效的目标 SKU')
    target = skus[ids.index(sku_uuid)]
    current_stock = target.get('stock')
    if type(current_stock) is not int or current_stock < 0:
        raise ValueError('目标 SKU 当前库存字段异常')
    if current_stock == target_stock:
        raise ValueError('目标 SKU 库存没有变化')
    body = {key: deepcopy(before[key]) for key in FIELDS if key in before}
    body.update(groupon_uuid=group, source_category_uuid=before['category_uuid'])
    if 'sku_attr_list' in before:
        body['sku_attr_list'] = deepcopy(before['sku_attr_list'])
    body['sku_list'] = [{key: deepcopy(sku[key]) for key in SKU_FIELDS if key in sku} for sku in skus]
    body['sku_list'][ids.index(sku_uuid)]['stock'] = target_stock
    return body


def execute_stock_sku(client, group, op, state, save):
    uid = op['goods_uuid']
    before = op['before']
    current = client.inventory(group, query=op['query']).get(uid)
    if not state.get('status'):
        if current != before:
            raise ValueError('商品或销售状态与库存计划不符，停止写入')
        state['status'] = 'sending'
        save()
        client.request('PUT', '/groupon/goods', body=op['body'])
        current = client.inventory(group, query=op['query']).get(uid)
    expected = deepcopy(before)
    target = next(sku for sku in expected['sku_list'] if sku['sku_uuid'] == op['sku_uuid'])
    target['stock'] = op['stock']
    if current != expected:
        raise ValueError('SKU 库存更新结果不符或已变化；保留状态，仅回查，不重复提交')
    state['status'] = 'done'
    save()


def execute(client, group, op, state, save):
    action = op['action']
    if action == 'freeze-sku':
        return execute_freeze_sku(client, group, op, state, save)
    if action == 'stock':
        return execute_stock_sku(client, group, op, state, save)
    if action == 'images':
        import goods_images
        return goods_images.execute(client, group, op, state, save)
    if action == 'append-variants':
        import append_variants
        return append_variants.execute(client, group, op, state, save)
    if action == 'create':
        body = op['body']
        resuming = state.get('status') in ('sending','done')
        recheck = op.get('identity_check') and not resuming and not identity_fresh(op)
        if recheck:
            # One whole-group snapshot serves both the same-title and the same-work check.
            from listing_identity import catalog_goods
            items = catalog_goods(client, group)
        else:
            items = client.category_goods(group, body['category_uuid'])
        same = [g for g in items if g['title'] == body['title']]
        if resuming:
            if len(same) != 1 or not matches(same[0], body):
                raise ValueError('创建结果不确定或已变化；停止且不重复创建，请人工核对')
            verify_created_images(same[0])
            state.update(status='done', goods_uuid=same[0]['goods_uuid']); save(); return
        if same:
            raise ValueError('同名商品已存在；核对原规格并追加规格，相同规格不重复添加，停止创建')
        if recheck:
            from listing_identity import reject_existing_work
            reject_existing_work(body['title'], items)
        files = managed_images(body)
        urls = {url: resolve_verified(client, digest, url) for url, digest in files.items()}
        request_body = with_image_urls(body, urls) if urls else body
        state['status'] = 'sending'; save()
        client.request('POST', '/groupon/goods', body=request_body)
        items = client.category_goods(group, body['category_uuid'])
        same = [g for g in items if g['title'] == body['title']]
        if len(same) != 1 or not matches(same[0], body):
            raise ValueError('创建请求已发送但回查不一致；禁止重复创建')
        verify_created_images(same[0])
        state.update(status='done', goods_uuid=same[0]['goods_uuid']); save()
        return
    uid = op['goods_uuid']
    before = op['before']
    source = client.category_goods(group, before['category_uuid'])
    target = client.category_goods(group, op['category_uuid']) if action == 'category' else source
    current = next((g for g in source + target if g['goods_uuid'] == uid), None)
    if not current:
        raise ValueError('找不到计划中的商品')
    if action == 'category':
        if state.get('status') and current['category_uuid'] == op['category_uuid']:
            state['status'] = 'done'; save(); return
        if current != before:
            raise ValueError('商品状态与计划不符')
        body = {'groupon_uuid':group, 'goods_uuid':uid, 'source_category_uuid':before['category_uuid'],
                'target_category_uuid':op['category_uuid']}
        state['status'] = 'sending'; save()
        client.request('PUT','/groupon/goods/category',body=body)
        after = client.category_goods(group,op['category_uuid'])
        if not any(g['goods_uuid'] == uid for g in after):
            raise ValueError('分类回查失败')
    else:
        # TOP/BOTTOM are absolute moves, so an interrupted request can be reconciled.
        if current.get('is_offline') != 0:
            raise ValueError('排序只支持上架中商品')
        from goods_images import snapshot
        def content(item):
            return {k:v for k,v in snapshot(item).items() if k != 'sorting'}
        if content(current) != content(before):
            raise ValueError('商品状态与计划不符')
        # A later TOP in this plan may have moved this already completed item.
        if state.get('status') == 'done':
            return
        source = [g for g in source if g.get('is_offline', 0) == 0]
        position = 0 if op['direction'] == 'TOP' else -1
        if state.get('status') and source and source[position]['goods_uuid'] == uid:
            state['status'] = 'done'; save(); return
        state['status'] = 'sending'; save()
        client.request('PUT','/groupon/goods/sorting',body={'groupon_uuid':group,
            'category_uuid':before['category_uuid'],'goods_uuid':uid,
            'direction':3 if op['direction'] == 'TOP' else 4})
        after = [g for g in client.category_goods(group,before['category_uuid']) if g.get('is_offline', 0) == 0]
        if not after or after[position]['goods_uuid'] != uid:
            raise ValueError('排序回查失败')
    state['status'] = 'done'; save()


def prepare(client, group, specs):
    from listing_identity import candidate_kind, catalog_goods, reject_existing_work
    categories = list(dict.fromkeys(c['category_uuid'] for c in client.categories(group)))
    operations = []
    seen_titles, seen_ids = set(), set()
    existing = None
    for spec in specs:
        if not isinstance(spec, dict):
            raise ValueError('目录操作必须是 JSON 对象')
        action = spec.get('action','create')
        if action == 'create':
            title = spec.get('title', '')
            parts = title.split(' - ', 1) if isinstance(title, str) else []
            if len(parts) != 2 or not all(part.strip() for part in parts):
                raise ValueError('上架标题必须为 Artist - Title，可追加括号发行日期')
            if not spec.get('variants'):
                raise ValueError('上架必须使用非空 variants；单个版本也需显式规格')
            body = create_body(group,spec)
            managed_images(body)
            if body['category_uuid'] not in categories or body['title'] in seen_titles:
                raise ValueError('分类不存在或创建标题重复')
            if any(candidate_kind(body['title'], title) for title in seen_titles):
                raise ValueError('计划中同一作品应合并为一个商品的 variants，不能重复创建')
            seen_titles.add(body['title'])
            if existing is None:
                existing = catalog_goods(client, group)
            reject_existing_work(body['title'], existing)
            operations.append({'action':action,'body':body,'identity_check':True,
                               'identity_checked_at':int(time.time())})
        elif action in ('category','sort','append-variants','images','freeze-sku','stock'):
            if action in ('freeze-sku', 'stock'):
                required = ('goods_uuid', 'sku_uuid', 'query')
            else:
                required = ('goods_uuid', 'source_category_uuid')
                if action in ('category', 'sort'):
                    required += ('category_uuid' if action == 'category' else 'direction',)
            if any(not spec.get(key) for key in required):
                raise ValueError(f'{action} 缺少必要字段')
            uid = spec['goods_uuid']
            if uid in seen_ids:
                raise ValueError('同一计划内商品只能有一个修改动作')
            seen_ids.add(uid)
            if action in ('freeze-sku', 'stock'):
                before = client.inventory(group, query=spec['query']).get(uid)
            else:
                items = client.category_goods(group,spec['source_category_uuid'])
                before = next((g for g in items if g['goods_uuid'] == uid),None)
            if not before: raise ValueError('找不到商品')
            op = {'action':action,'goods_uuid':uid,'before':before}
            if action == 'freeze-sku':
                op.update(sku_uuid=spec['sku_uuid'], query=spec['query'],
                          body=freeze_sku_body(group, before, spec['sku_uuid']))
            elif action == 'stock':
                has_stock, has_delta = 'stock' in spec, 'delta' in spec
                if has_stock == has_delta:
                    raise ValueError('stock 操作必须且只能指定 stock 或 delta 之一')
                if has_delta:
                    delta = spec['delta']
                    if type(delta) is not int or delta == 0:
                        raise ValueError('delta 必须为非零整数')
                    sku = next((s for s in (before.get('sku_list') or []) if s.get('sku_uuid') == spec['sku_uuid']), None)
                    if not sku or type(sku.get('stock')) is not int:
                        raise ValueError('商品缺少唯一有效的目标 SKU')
                    target_stock = sku['stock'] + delta
                else:
                    target_stock = spec['stock']
                op.update(sku_uuid=spec['sku_uuid'], query=spec['query'], stock=target_stock,
                          body=stock_sku_body(group, before, spec['sku_uuid'], target_stock))
            elif action == 'images':
                import goods_images
                op['body'] = goods_images.build(group, before, spec)
                if 'cover_digest' in op['body']:
                    op['before'] = goods_images.snapshot(before)
            elif action == 'append-variants':
                import append_variants
                op['body'] = append_variants.build(group, before, spec)
                if 'image_digest_list' in op['body']:
                    from goods_images import snapshot
                    op.update(before=snapshot(before), body=snapshot(op['body']))
            elif action == 'category':
                if spec['category_uuid'] not in categories: raise ValueError('目标分类不存在')
                op['category_uuid'] = spec['category_uuid']
            else:
                if spec['direction'] not in ('TOP','BOTTOM'): raise ValueError('仅支持 TOP/BOTTOM 绝对排序')
                from goods_images import snapshot
                op['before'] = snapshot(before)
                op['direction'] = spec['direction']
            operations.append(op)
        else: raise ValueError('不支持的目录动作')
    if not operations: raise ValueError('计划不能为空')
    return operations


def run(client, document, path, yes=False):
    from pintuanya import digest
    checked = deepcopy(document)
    checksum = checked.pop('sha256',None)
    if (checksum != digest(checked) or document.get('kind') != 'catalog'
            or document.get('version') != 1 or not document.get('operations')):
        raise ValueError('目录计划校验失败')
    group = document['groupon_uuid']
    if not yes and input(f"输入 APPLY {len(document['operations'])} 执行: ") != f"APPLY {len(document['operations'])}":
        raise ValueError('已取消')
    state_path = Path(str(path)+'.state.json')
    state = json.loads(state_path.read_text()) if state_path.exists() else {'sha256':checksum,'items':{}}
    if state.get('sha256') != checksum: raise ValueError('执行记录不属于本计划')
    def save():
        temporary = state_path.with_suffix('.tmp')
        temporary.write_text(json.dumps(state,ensure_ascii=False,indent=2),encoding='utf-8')
        temporary.replace(state_path)
    for index, op in enumerate(document['operations']):
        item = state['items'].setdefault(str(index),{})
        done = item.get('status') == 'done'
        result = execute(client,group,op,item,save)
        if not done and item.get('status') == 'done':
            kind = op['action']
            restocked = kind == 'stock' and any(
                sku['sku_uuid'] == op['sku_uuid'] and 0 < sku['stock'] < op['stock']
                for sku in op['before']['sku_list'])
            if kind in ('create', 'append-variants') or restocked:
                import rotation
                rotation.record_event(group, item.get('goods_uuid') or op.get('goods_uuid'),
                                      kind, [checksum, index],
                                      [op['sku_uuid']] if restocked else (result or []))
        print(json.dumps({'index':index,**item},ensure_ascii=False))


class ImageRejected(ValueError):
    """A definite rejection that allows trying a different prepared image."""


class ImageAuditFailed(ImageRejected):
    """A terminal audit rejection, distinct from network errors and pending tasks."""
    def __init__(self, result):
        self.status = result['status']
        self.reason = result['reason']
        self.digest = result['digest']
        super().__init__(f"图片审核任务失败（status={self.status}）：{self.reason}；digest={self.digest}；{result['next_step']}；可用 image-status 回查")


def upload_images(client, paths, max_attempts=3):
    """Try prepared repairs only after rejection; never retry uncertain writes."""
    import sys
    import time
    if type(max_attempts) is not int or not 1 <= max_attempts <= 3:
        raise ValueError('图片最多尝试 1 至 3 次')
    candidates, seen = [], set()
    for path in paths:
        _, _, md5 = image_file(path)
        if md5 not in seen:
            candidates.append(path)
            seen.add(md5)
        if len(candidates) == max_attempts:
            break
    if not candidates:
        raise ValueError('至少需要一张图片')
    for index, path in enumerate(candidates):
        try:
            return upload_image(client, path)
        except ImageRejected as error:
            print(f'图片尝试 {index + 1}/{len(candidates)} 未通过：{error}', file=sys.stderr)
            if index + 1 == len(candidates):
                print('图片循环已停止；没有更多候选或已达到次数上限，未使用失败图片。', file=sys.stderr)
                raise
            print('5 秒后上传下一张已处理图片并重新审核。', file=sys.stderr)
            time.sleep(5)


def image_file(path):
    """Validate the local file and identify the exact bytes used by audit."""
    import hashlib
    path = Path(path)
    if path.stat().st_size > 20 * 1024 * 1024:
        raise ValueError('图片超过 20 MB')
    data = path.read_bytes()
    suffix = path.suffix.lower().lstrip('.')
    signatures = {'png': data.startswith(b'\x89PNG\r\n\x1a\n'),
                  'jpg': data.startswith(b'\xff\xd8\xff'),
                  'jpeg': data.startswith(b'\xff\xd8\xff'),
                  'webp': data.startswith(b'RIFF') and data[8:12] == b'WEBP'}
    if not signatures.get(suffix):
        raise ValueError('仅支持内容与扩展名一致的 PNG/JPEG/WebP')
    return data, suffix, hashlib.md5(data).hexdigest()


def upload_reason(value, secrets=()):
    """Expose only a bounded, credential-redacted server error field."""
    import re
    from pintuanya import safe_error
    if not isinstance(value, str) or not value.strip():
        return '服务端未提供具体原因'
    for secret in secrets:
        if secret:
            value = value.replace(secret, '[已隐藏]')
    value = safe_error(value)
    value = re.sub(r'(?i)\b(token|cookie|authorization|code|state)\s*[:=]\s*[^\s,;]+',
                   r'\1=[已隐藏]', value)
    return ' '.join(value.split())[:300]


def audit_result(client, md5, secrets=()):
    data = client.request('GET', '/file/audit/status', params={'digest': md5}).get('data')
    data = data if isinstance(data, dict) else {}
    status = data.get('status')
    return {'digest': md5, 'stage': 'audit', 'status': status,
            'usable': status == 2,
            'reason': upload_reason(data.get('error_message'), secrets) if status != 2 else '',
            'next_step': ('审核任务失败；不能据此判定是内容违规或限流；核实具体原因后再处理'
                          if status == 3 else
                          '审核通过' if status == 2 else
                          '只回查 image-status，不要重新上传或使用未通过审核的图片')}


def image_status(client, path):
    """Read-only recovery: no token request or storage upload."""
    _, _, md5 = image_file(path)
    try:
        url = file_url(client, md5)
        if url:
            return verified_upload(md5, url)
    except ValueError as error:
        from pintuanya import LoginError
        if isinstance(error, LoginError):
            raise
        return {'digest': md5, 'stage': 'cdn', 'usable': False, 'reason': str(error)}
    result = audit_result(client, md5)
    if result['usable']:
        result.update(stage='cdn', usable=False, reason='审核通过，现行 CDN 文件尚不可查',
                      next_step='稍后用 image-status 回查')
    return result


def verified_upload(md5, url):
    verify_download(url)
    return {'digest': md5, 'stage': 'cdn', 'status': 2, 'usable': True,
            'url': image_identity(url), 'reason': ''}


def upload_image(client, path):
    """Use the same MD5/token/audit flow as the web client (Qiniu region z0)."""
    import time
    import uuid
    import urllib.request
    import os
    data, suffix, md5 = image_file(path)
    existing = file_url(client, md5)
    if existing:
        return verified_upload(md5, existing)
    token = client.request('POST','/file/token',body={'dir':'groupon-goods','digest':md5,'suffix':suffix}).get('data') or {}
    if not token.get('token') or not token.get('key'):
        raise ValueError('未获取到上传凭据')
    key = token['key']
    if not key.startswith('groupon-goods/') or any(c in key for c in '\r\n"'):
        raise ValueError('上传路径异常')
    boundary = uuid.uuid4().hex
    chunks = []
    for name, value in [('key',key),('token',token['token'])]:
        chunks.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
    chunks.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="image.{suffix}"\r\nContent-Type: application/octet-stream\r\n\r\n'.encode())
    chunks.extend([data,f'\r\n--{boundary}--\r\n'.encode()])
    request = urllib.request.Request('https://upload.qiniup.com/',data=b''.join(chunks),method='POST',
        headers={'Content-Type':f'multipart/form-data; boundary={boundary}'})
    try:
        opener = urllib.request.urlopen
        if os.getenv('PINTUANYA_TRANSPORT') == 'curl':
            from http_transport import upload
            opener = upload
        with opener(request,timeout=60) as response:
            result = json.load(response)
    except (OSError,ValueError):
        raise ValueError(f'图片存储上传结果不确定；digest={md5}；先用 image-status 回查，不要重新上传；详细响应已隐藏') from None
    if isinstance(result, dict) and (result.get('error') or result.get('success') is False
            or str(result.get('code')) not in ('None', '0', '200')):
        reason = upload_reason(result.get('error') or result.get('error_message')
                               or result.get('message') or result.get('msg'), (token['token'],))
        error_class = ImageRejected if any(word in reason for word in ('不符合规范', '审核失败', '审核不通过', '违规')) else ValueError
        raise error_class(f'图片存储/回调失败：{reason}；digest={md5}；先用 image-status 回查；未进入审核轮询')
    if isinstance(result, dict) and result.get('key', key) != key:
        raise ValueError('上传返回的文件标识不一致')
    for _ in range(10):
        status = audit_result(client, md5, (token['token'],))
        if status['usable']:
            url = file_url(client, md5)
            if not url:
                raise ValueError(f'图片已审核，现行 CDN 文件尚不可查；digest={md5}；稍后用 image-status 回查')
            return verified_upload(md5, url)
        if status['status'] == 3:
            raise ImageAuditFailed(status)
        time.sleep(1)
    raise ValueError(f'图片审核尚未完成；digest={md5}；用 image-status 回查，不要重新上传或使用未通过审核的图片')
