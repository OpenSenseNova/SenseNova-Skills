"""不可变材质记录；原图取样坐标与绘制映射分别记录。"""
import hashlib
import json
import math
import re

VERSION = 2
ALGORITHM = 'masked-texture-v1'
MAX_PIXELS = 524288
MAX_SIDE = 2048
HASH = re.compile(r'[a-f0-9]{64}')
FIELDS = {'version', 'algorithm', 'source_sha256', 'source_box', 'mask_sha256', 'asset_sha256', 'width', 'height', 'seed', 'donor_size', 'mapping'}


def valid_box(box):
    return (isinstance(box, list) and len(box) == 4 and all(type(v) is int for v in box)
            and min(box[:2]) >= 0 and all(16 <= v <= MAX_SIDE for v in box[2:]) and box[2]*box[3] <= MAX_PIXELS)


def valid_material(record):
    if not isinstance(record, dict) or set(record) != FIELDS:
        return False
    if record['version'] != VERSION or record['algorithm'] != ALGORITHM or not valid_box(record['source_box']):
        return False
    if not all(isinstance(record[k], str) and HASH.fullmatch(record[k]) for k in ('source_sha256', 'mask_sha256', 'asset_sha256')):
        return False
    if [record['width'], record['height']] != record['source_box'][2:]:
        return False
    if type(record['seed']) is not int or not 0 <= record['seed'] <= 2**32-1:
        return False
    if type(record['donor_size']) is not int or not 16 <= record['donor_size'] <= min(128, record['width'], record['height']):
        return False
    m = record['mapping']
    return (isinstance(m, dict) and set(m) == {'space', 'origin', 'scale', 'repeat'} and m['space'] == 'page'
            and m['repeat'] == 'tile' and isinstance(m['origin'], list) and isinstance(m['scale'], list)
            and len(m['origin']) == len(m['scale']) == 2
            and all(type(v) in (int, float) and math.isfinite(v) for v in m['origin'] + m['scale'])
            and all(abs(v) <= 100000 for v in m['origin']) and all(.05 <= v <= 20 for v in m['scale']))


def recipe_key(record):
    keys = ('version', 'algorithm', 'source_sha256', 'source_box', 'mask_sha256', 'seed', 'donor_size', 'mapping')
    value = {key: record[key] for key in keys}
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def pattern_attributes(record, page_origin=(0, 0)):
    if not valid_material(record):
        raise ValueError('无效的公共材质记录')
    m = record['mapping'];x, y = m['origin'];sx, sy = m['scale']
    return dict(patternUnits='userSpaceOnUse', width=str(record['width']), height=str(record['height']),
                patternTransform=f'matrix({sx:g} 0 0 {sy:g} {x-page_origin[0]:g} {y-page_origin[1]:g})')
