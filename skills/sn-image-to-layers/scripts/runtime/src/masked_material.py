"""公共材质库适配；不复制掩膜或补全算法。仅加载随管线交付的固定版本。"""
import base64
import hashlib
import io
import json
from pathlib import Path
import sys
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'vendor'))
from texture_material import propose_mask, sample_source, valid_material, recipe_key, pattern_attributes, decode_mask


def validate(record, source, png, mask):
    if not valid_material(record):
        raise ValueError('Invalid public texture material')
    for field, data in [('source_sha256', source), ('asset_sha256', png), ('mask_sha256', mask)]:
        if hashlib.sha256(data).hexdigest() != record[field]:
            raise ValueError('Texture hash mismatch: '+field)
    for data in (png, mask):
        with Image.open(io.BytesIO(data)) as image:
            if image.format != 'PNG' or list(image.size) != record['source_box'][2:] or image.is_animated:
                raise ValueError('Texture dimensions differ from source_box')
            image.verify()
    decode_mask(mask, record['source_box'][2:])
    with Image.open(io.BytesIO(source)) as image:
        x,y,w,h = record['source_box']
        if x+w > image.width or y+h > image.height:
            raise ValueError('Texture source_box outside source')
    return recipe_key(record)


def main(request):
    source = Path(request['source'])
    if request['operation'] == 'prepare':
        if request.get('donor_mask'):
            mask = Path(request['donor_mask']).read_bytes()
            decode_mask(mask, request['source_box'][2:])
            if hashlib.sha256(source.read_bytes()).hexdigest() != request['source_sha256'] or hashlib.sha256(mask).hexdigest() != request['mask_sha256']:
                raise ValueError('Manual donor mask source/hash mismatch')
            mask_stats = {'source':'manual_donor_mask'}
        else:
            mask, mask_stats = propose_mask(source, request['source_box'], request.get('foreground'), 2)
        donor = min(96, max(16, min(request['source_box'][2:])//2))
        result = sample_source(source, request['source_box'], mask, 20261113, donor)
        result['stats']['automatic_mask'] = mask_stats
    elif request['operation'] == 'validate':
        if not valid_material(request['texture']):
            raise ValueError('Invalid public texture material')
        result = {'texture': request['texture'], 'png': Path(request['asset']).read_bytes(), 'mask_png': Path(request['mask']).read_bytes()}
    else:
        raise ValueError('Unknown material operation')
    record = result['texture']
    result['recipe_key'] = validate(record, source.read_bytes(), result['png'], result['mask_png'])
    result['pattern_attributes'] = pattern_attributes(record)
    for field in ('png', 'mask_png'):
        result[field] = base64.b64encode(result[field]).decode()
    return result


if __name__ == '__main__':
    try:
        print(json.dumps({'ok': True, **main(json.load(sys.stdin))}))
    except (ValueError, OSError, KeyError, TypeError) as error:
        print(json.dumps({'ok': False, 'error': str(error)})); sys.exit(1)
