"""Validate and mask only the content supplied explicitly in a manual report."""
from __future__ import annotations

import base64
from io import BytesIO
import re


MAX_RUNS = 256
MAX_TEXT = 4000
MAX_IMAGES = 3
MAX_IMAGE_BYTES = 768 * 1024
MAX_TOTAL_IMAGE_BYTES = 1536 * 1024
MAX_IMAGE_SIDE = 1920

_INVALID_TEXT = re.compile(r'[\x00-\x08\x0b-\x1f\x7f\ud800-\udfff]')
# Run each pattern on the original text so overlapping matches cannot conceal
# each other. This is a best-effort aid to the user's review, including on paste.
_SENSITIVE = tuple(re.compile(pattern, re.IGNORECASE) for pattern in (
    r'-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)',
    r"""["']?(?:authorization|cookie)["']?\s*[:=：]\s*[^\n]+""",
    r"""["']?(?:token|password|passwd|passphrase|pwd|secret|api[ _-]?key|access[ _-]?key(?:[ _-]?id)?|"""
    r"""private[ _-]?key|session[ _-]?id|\bkey|密码|口令|令牌|密钥|配对码|验证码)["']?(?:\s*[:=：]\s*|[ \t]+)"""
    r"""(?:(?:bearer|basic)\s+)?(?:"(?:\\.|[^"\\\n])*"?|'(?:\\.|[^'\\\n])*'?|[^\s,;，；]+)""",
    r'(?:bearer|basic)\s+\S+|(?:sk-|gh[pousr]_|github_pat_|AKIA)[a-z0-9_=-]{8,}',
    r'eyJ[a-z0-9_-]+\.[a-z0-9_-]+\.[a-z0-9_-]+|[a-f0-9]{32,}|[a-z0-9+/=_-]{120,}',
    r'(?<![\w.+%-])[\w.+%-]+@[\w.-]+\.[\w-]+',
    r'(?<!\d)(?:\+?\d{1,3}[ -]?)?(?:\(\d{2,4}\)|\d{2,4})[ -]?\d{3,4}[ -]?\d{4}(?!\d)',
    r'(?:[a-z][a-z0-9+.-]{0,30}://[^\s/]+@|file:/+|(?<![a-z0-9])[a-z]:[\\/]|\\\\|~[\\/]|'
    r'%(?:userprofile|appdata|localappdata)%[\\/]|/(?:home|users|mnt|tmp|private|var|root|volumes|work)/)'
    r'[^\n\t"<>|,;，；。]*',
))


def _mask(text):
    masked = list(text)
    for pattern in _SENSITIVE:
        for match in pattern.finditer(text):
            for index in range(*match.span()):
                if text[index] not in '\n\t':
                    masked[index] = '█'
    return ''.join(masked)


def _plain_jfif(data):
    """Allow only the editor's JFIF header, tables and one baseline JPEG scan."""
    if (not data.startswith(b'\xff\xd8\xff\xe0\x00\x10JFIF\x00')
            or data[18:20] != b'\x00\x00' or not data.endswith(b'\xff\xd9')):
        return False
    offset = 20
    while offset + 4 < len(data):
        marker = data[offset:offset + 2]
        size = int.from_bytes(data[offset + 2:offset + 4], 'big')
        if size < 2:
            return False
        offset += 2 + size
        if marker == b'\xff\xda':  # Entropy data can only contain stuffed FF and restart markers.
            return offset < len(data) - 2 and not re.search(rb'\xff(?!\x00|[\xd0-\xd7])', data[offset:-2])
        if marker not in (b'\xff\xc0', b'\xff\xc4', b'\xff\xdb', b'\xff\xdd'):
            return False
    return False


def _image_bytes(encoded):
    if type(encoded) is not str or not encoded:
        raise ValueError('图片内容为空或格式不正确，请重新插入。')
    if len(encoded) > 4 * ((MAX_IMAGE_BYTES + 2) // 3):
        raise ValueError('单张图片不能超过 768 KiB，请缩小后重新插入。')
    try:
        data = base64.b64decode(encoded, validate=True)
    except ValueError:
        raise ValueError('图片编码无效，请重新插入。') from None
    if len(data) > MAX_IMAGE_BYTES or base64.b64encode(data).decode('ascii') != encoded or not _plain_jfif(data):
        raise ValueError('图片需要使用不含附加信息的 JPEG 格式，请重新插入。')
    # Keep image decoders off the automatic report and text-only paths.
    from PIL import Image

    try:
        with Image.open(BytesIO(data), formats=('JPEG',)) as image:
            if max(image.size) <= MAX_IMAGE_SIDE:
                image.load()
                return len(data)
    except (Image.DecompressionBombError, OSError, SyntaxError, ValueError, IndexError):
        raise ValueError('图片损坏或尺寸过大，请重新插入。') from None
    raise ValueError('图片宽高均不能超过 1920 像素，请缩小后重新插入。')


def sanitize(content):
    """Return a detached, validated schema 2 run list with sensitive text masked."""
    if type(content) is not list or not 1 <= len(content) <= MAX_RUNS:
        raise ValueError('反馈内容应包含 1 至 256 个片段，请减少格式切换或图片。')
    runs = []
    characters = images = total_bytes = 0
    for run in content:
        if type(run) is dict and run.keys() == {'text', 'style'}:
            text, style = run['text'], run['style']
            if type(style) is not int or not 0 <= style <= 15:
                raise ValueError('反馈文字格式无效，请清除格式后重试。')
            if type(text) is not str or not text or _INVALID_TEXT.search(text):
                raise ValueError('反馈含有空文字片段或不支持的字符，请检查后重试。')
            characters += len(text)
            if characters > MAX_TEXT:
                raise ValueError('反馈文字不能超过 4000 个字符。')
            runs.append({'text': text, 'style': style})
        elif type(run) is dict and run.keys() == {'image'}:
            images += 1
            if images > MAX_IMAGES:
                raise ValueError('每份反馈最多插入 3 张图片。')
            total_bytes += _image_bytes(run['image'])
            if total_bytes > MAX_TOTAL_IMAGE_BYTES:
                raise ValueError('图片合计不能超过 1.5 MiB，请缩小或移除部分图片。')
            runs.append({'image': run['image']})
        else:
            raise ValueError('反馈只能包含带格式的文字和图片。')

    # A single token can span several formatting changes or an inline image.
    # Keep character offsets intact so styles and image positions are preserved.
    masked = _mask(''.join(run.get('text', '') for run in runs))
    offset = 0
    for run in runs:
        if 'text' in run:
            end = offset + len(run['text'])
            run['text'] = masked[offset:end]
            offset = end
    return runs
