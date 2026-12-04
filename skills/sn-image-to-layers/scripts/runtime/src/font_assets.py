"""按清单解析图层字体，兼容历史 SVG 的内嵌字体。"""
import base64
from collections import OrderedDict
from functools import lru_cache
import hashlib
import io
import json
from pathlib import Path
import re
from threading import Lock

from fontTools.ttLib import TTFont

DIGEST = re.compile(r'[0-9a-f]{64}')
EMBEDDED = re.compile(r"""font-family:\s*["']([^"']+)["'];src:url\(["']data:font/(?:ttf|otf);base64,([A-Za-z0-9+/=]+)""")
_faces = OrderedDict()
_lock = Lock()


def aliases(source):
    """用子串查找取出字体别名，历史 SVG 常有几十 MB，正则扫描明显更慢。"""
    found = []
    position = 0
    while (start := source.find('font-', position)) != -1:
        digest = source[start + 5:start + 69]
        if DIGEST.fullmatch(digest):
            found.append(digest)
        position = start + 5
    return found


def _face(data, digest, alias):
    with _lock:
        if digest not in _faces:
            with TTFont(io.BytesIO(data), lazy=True) as font:
                family = font['name'].getDebugName(1) or font['name'].getDebugName(16)
            _faces[digest] = family, data
            if len(_faces) > 8:
                _faces.popitem(last=False)
        _faces.move_to_end(digest)
        family, data = _faces[digest]
    return family or alias, data


@lru_cache(maxsize=8)
def _verified_face(file, identity, digest):
    data = file.read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f'字体文件哈希不符：{file.name}')
    return _face(data, digest, 'font-' + digest)


def _file_face(run, file, digest):
    file = file.resolve()
    if not file.is_relative_to(run):
        raise ValueError('字体路径超出运行目录')
    try:
        stat = file.stat()
    except FileNotFoundError:
        return None
    identity = stat.st_dev, stat.st_ino, stat.st_size, stat.st_ctime_ns
    return _verified_face(file, identity, digest)


def layer_fonts(run, layer, source=None, scene=None):
    run = Path(run).resolve()
    svg = (run / layer['svg']).resolve()
    if not svg.is_relative_to(run):
        raise ValueError('字体来源 SVG 超出运行目录')
    if source is None:
        source = svg.read_text()
    render = (layer.get('quality') or {}).get('fontRender') or {}
    if 'resources' not in render:
        report = svg.parent / (render.get('layoutFile') or 'font-render.json')
        if not report.resolve().is_relative_to(run):
            raise ValueError('字体报告路径超出运行目录')
        if report.is_file():
            render = json.loads(report.read_text())
    resources = {r['sha256']: r for r in render.get('resources', [])}
    scene = scene or {}
    shared = {r['sha256']: r['href'] for r in scene.get('fontResources', [])}
    fonts = {}
    for digest in dict.fromkeys(aliases(source)):
        file = resources.get(digest, {}).get('file')
        face = _file_face(run, svg.parent / file, digest) if file else None
        if face is None and digest in shared:
            base = run / 'scenes' / scene['dataset'] / scene['sample_id']
            face = _file_face(run, base / shared[digest], digest)
        if face:
            fonts['font-' + digest] = face
    # 外置字体之后源文本不再含内嵌数据，先做一次子串判断避免逐字节扫描。
    if 'data:font/' not in source:
        return fonts
    for match in EMBEDDED.finditer(source):
        alias = match[1]
        if alias in fonts:
            continue
        data = base64.b64decode(match[2], validate=True)
        digest = hashlib.sha256(data).hexdigest()
        if alias.startswith('font-') and DIGEST.fullmatch(alias[5:]) and alias[5:] != digest:
            raise ValueError('SVG 内嵌字体哈希不符')
        fonts[alias] = _face(data, digest, alias)
    return fonts
