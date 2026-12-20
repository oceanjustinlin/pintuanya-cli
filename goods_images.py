"""Change goods cover/gallery through the existing full goods update protocol."""
from copy import deepcopy
import re
from urllib.parse import urlsplit, urlunsplit
from append_variants import FIELDS, SKU_FIELDS


def image_identity(url):
    if isinstance(url, str):
        parts = urlsplit(url)
        if (parts.scheme == 'https' and parts.netloc in ('assets.pintuanya.com', 'img.pintuanya.com')
                and parts.path.startswith('/groupon-goods/')):
            return urlunsplit(parts._replace(query='', fragment=''))
    return url


def snapshot(item):
    result = deepcopy(item)
    for entry in [result, *(result.get('sku_list') or [])]:
        if 'cover' in entry:
            entry['cover'] = image_identity(entry['cover'])
    if result.get('image_list'):
        result['image_list'] = [image_identity(url) for url in result['image_list']]
    return result


def build(group, before, spec):
    from catalog import create_body
    skus = before.get('sku_list') or []
    if not skus or not all(s.get('sku_uuid') for s in skus):
        raise ValueError('商品缺少有效SKU，停止图片更新')
    # Reuse image URL validation without changing any SKU values.
    checked = create_body(group, {'title': before['title'], 'category_uuid': before['category_uuid'],
                                 'images': spec.get('images', []), 'price': '1'})
    body = {k: deepcopy(before[k]) for k in FIELDS if k in before}
    body.update(groupon_uuid=group, source_category_uuid=before['category_uuid'])
    body['cover'] = checked['cover']
    images = checked['image_list'] + ([before['cover']] if before.get('cover') else [])
    body['image_list'] = list(dict.fromkeys(images + (before.get('image_list') or [])))
    body['sku_attr_list'] = deepcopy(before.get('sku_attr_list'))
    body['sku_list'] = [{k: deepcopy(s[k]) for k in SKU_FIELDS if k in s} for s in skus]
    if 'image_digest_list' in spec or 'sku_image_indices' in spec:
        images = checked['image_list']
        digests = spec.get('image_digest_list')
        indices = spec.get('sku_image_indices')
        if (not isinstance(digests, list) or len(digests) != len(images)
                or any(not isinstance(digest, str) or not re.fullmatch('[0-9a-f]{32}', digest)
                       for digest in digests)
                or any(not url.startswith('https://assets.pintuanya.com/groupon-goods/')
                       or url != image_identity(url) for url in images)):
            raise ValueError('替换图片需要现行 CDN 文件路径及逐张对应的 MD5 摘要')
        if (not isinstance(indices, dict) or set(indices) != {s['sku_uuid'] for s in skus}
                or any(type(index) is not int or not 0 <= index < len(images)
                       for index in indices.values())):
            raise ValueError('替换图片需要为每个 SKU 指定有效的相册索引')
        body.update(image_list=images, cover_digest=digests[0], image_digest_list=digests)
        for sku in body['sku_list']:
            index = indices[sku['sku_uuid']]
            sku.update(cover=images[index], cover_digest=digests[index])
    return body


def matches(item, before, body):
    expected = deepcopy(before)
    expected.update(cover=body['cover'], image_list=body['image_list'])
    if 'cover_digest' in body:
        item = snapshot(item)
        for key in ('cover_digest', 'image_digest_list'):
            if key in item or key in expected:
                expected[key] = body[key]
        for actual, old, update in zip(item['sku_list'], expected['sku_list'], body['sku_list']):
            old['cover'] = update['cover']
            if 'cover_digest' in actual or 'cover_digest' in old:
                old['cover_digest'] = update['cover_digest']
    return ({k: v for k, v in item.items() if k != 'sorting'} ==
            {k: v for k, v in expected.items() if k != 'sorting'})


def execute(client, group, op, state, save):
    before, body = op['before'], op['body']
    def current():
        return next((g for g in client.category_goods(group, before['category_uuid'])
                     if g['goods_uuid'] == before['goods_uuid']), None)
    item = current()
    if state.get('status'):
        if not item or not matches(item, before, body):
            raise ValueError('图片更新结果不确定或已变化；仅回查，不重复PUT')
        state['status'] = 'done'; save(); return
    managed = 'cover_digest' in body
    if not item or (snapshot(item) if managed else item) != before:
        raise ValueError('商品或销售状态与图片计划不符，停止写入')
    if managed:
        signed_urls = {}
        for url, digest in zip(body['image_list'], body['image_digest_list']):
            data = client.request('GET', '/file', params={
                'dir': 'groupon-goods', 'bucket_type': 0, 'digest': digest,
            }).get('data') or {}
            signed = data.get('url')
            if image_identity(signed) != url:
                raise ValueError('图片文件与计划中的 CDN 路径不符，停止写入')
            signed_urls[url] = signed
        body = deepcopy(body)
        body['cover'] = signed_urls[body['cover']]
        body['image_list'] = [signed_urls[url] for url in body['image_list']]
        for sku in body['sku_list']:
            sku['cover'] = signed_urls[sku['cover']]
    state['status'] = 'sending'; save()
    client.request('PUT', '/groupon/goods', body=body)
    item = current()
    if not item or not matches(item, before, op['body']):
        raise ValueError('图片更新回查不一致；保留状态，禁止重复提交')
    state['status'] = 'done'; save()
