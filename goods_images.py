"""Change goods cover/gallery through the existing full goods update protocol."""
from copy import deepcopy
from append_variants import FIELDS, SKU_FIELDS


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
    return body


def matches(item, before, body):
    expected = deepcopy(before)
    expected.update(cover=body['cover'], image_list=body['image_list'])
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
    if item != before:
        raise ValueError('商品或销售状态与图片计划不符，停止写入')
    state['status'] = 'sending'; save()
    client.request('PUT', '/groupon/goods', body=body)
    item = current()
    if not item or not matches(item, before, body):
        raise ValueError('图片更新回查不一致；保留状态，禁止重复提交')
    state['status'] = 'done'; save()
