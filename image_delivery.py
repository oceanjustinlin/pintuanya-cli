"""Resolve and verify the current PinTuanya image CDN without sending API credentials."""
import os
from urllib.parse import urlsplit, urlunsplit

from http_transport import raw_request


CDN = 'assets.pintuanya.com'
LEGACY_CDN = 'img.pintuanya.com'
IMAGE_PREFIX = '/groupon-goods/'


def image_identity(url):
    if isinstance(url, str):
        parts = urlsplit(url)
        if (parts.scheme == 'https' and parts.netloc in (CDN, LEGACY_CDN)
                and parts.path.startswith(IMAGE_PREFIX)):
            return urlunsplit(parts._replace(query='', fragment=''))
    return url


def file_url(client, digest):
    data = client.request('GET', '/file', params={
        'dir': 'groupon-goods', 'bucket_type': 0, 'digest': digest,
    }).get('data') or {}
    url = data.get('url')
    if not url:
        return None
    if data.get('digest') != digest or not isinstance(url, str) or not is_current_cdn(url):
        raise ValueError(f'图片文件摘要或现行 CDN 地址不符；digest={digest}；请用 image-status 回查')
    return url


def is_current_cdn(url):
    parts = urlsplit(url)
    return parts.scheme == 'https' and parts.netloc == CDN and parts.path.startswith(IMAGE_PREFIX)


def verify_download(url):
    if not is_current_cdn(url):
        raise ValueError('图片下载验证需要拼团呀现行 CDN 地址')
    try:
        status, headers, data = raw_request(url, timeout=15,
                                            transport=os.getenv('PINTUANYA_TRANSPORT', 'urllib'))
    except (ValueError, OSError):
        raise ValueError('图片 CDN 下载失败；请用 image-status 回查') from None
    if status != 200:
        raise ValueError(f'图片 CDN 下载返回 HTTP {status}；请用 image-status 回查')
    mime = headers.get('Content-Type', '').split(';', 1)[0].strip().lower()
    jpeg = data.startswith(b'\xff\xd8\xff') and data.endswith(b'\xff\xd9')
    png = data.startswith(b'\x89PNG\r\n\x1a\n') and data.endswith(b'IEND\xaeB`\x82')
    webp = (data.startswith(b'RIFF') and data[8:12] == b'WEBP'
            and int.from_bytes(data[4:8], 'little') + 8 == len(data))
    if not ((mime == 'image/jpeg' and jpeg) or (mime == 'image/png' and png)
            or (mime == 'image/webp' and webp)):
        raise ValueError('图片 CDN 返回的内容不是完整 PNG/JPEG/WebP；请用 image-status 回查')


def resolve_verified(client, digest, expected_url):
    url = file_url(client, digest)
    if not url or image_identity(url) != expected_url:
        raise ValueError(f'图片文件与计划中的 CDN 路径不符；digest={digest}')
    verify_download(url)
    return url
