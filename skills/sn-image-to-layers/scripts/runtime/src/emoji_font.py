"""固定 emoji 字体：整簇 shaping、COLRv0 分层栅格化，同一字面留给 SVG/PPTX。"""
from copy import deepcopy
import hashlib
import io
import json
from functools import lru_cache
from pathlib import Path

from fontTools.ttLib import TTFont
from fontTools.ttLib.tables._c_m_a_p import CmapSubtable
from PIL import Image, ImageFont
if __package__:
    from .font_cache import find_pinned_font, publish_font
else:
    from font_cache import find_pinned_font, publish_font


class EmojiFailure(ValueError):
    def __init__(self, reason, **details):
        super().__init__(reason)
        self.details = details


MANIFEST = Path(__file__).resolve().parents[1] / 'fonts' / 'emoji.json'


def portable_font(data):
    # Chromium 可在 shaping 前略过 VS16；只补 Unicode 键帽的等价连字，不改字形或原文。
    font = TTFont(io.BytesIO(data), recalcTimestamp=False)
    cmap = font.getBestCmap()
    selector, keycap = cmap.get(0xfe0f), cmap.get(0x20e3)
    bases = {cmap.get(ord(c)) for c in '#*0123456789'} - {None}
    added = 0
    if selector and keycap and 'GSUB' in font:
        for lookup in font['GSUB'].table.LookupList.Lookup:
            for subtable in lookup.SubTable:
                for first, ligatures in getattr(subtable, 'ligatures', {}).items():
                    if first not in bases or any(l.Component == [keycap] for l in ligatures):
                        continue
                    source = next((l for l in ligatures if l.Component == [selector, keycap]), None)
                    if source:
                        alias = deepcopy(source); alias.Component = [keycap]; alias.CompCount = 2
                        ligatures.append(alias); added += 1
    if not added:
        return data, 0
    family = 'Pipeline Twemoji v1'
    names = {1:family, 3:family, 4:family, 6:'PipelineTwemoji-v1', 16:family}
    for record in list(font['name'].names):
        if record.nameID in names:
            font['name'].setName(names[record.nameID], record.nameID, record.platformID, record.platEncID, record.langID)
    for identifier, value in names.items():
        font['name'].setName(value, identifier, 3, 1, 0x409)
    output = io.BytesIO(); font.save(output)
    return output.getvalue(), added


def resolve_emoji(root, override=None):
    from font_resources import font_info
    spec = json.loads(MANIFEST.read_text())
    def publish(data, filename, adaptation=None):
        license_name = 'Twemoji-LICENSE.md'
        provenance = {'source': 'fixed_emoji', 'provider': 'fixed_emoji', **spec,
                      'upstream_sha256': spec['sha256'], 'license_filename': license_name,
                      'adaptation': adaptation}
        return publish_font(root, filename, data, provenance,
                            {license_name: MANIFEST.with_name(license_name).read_bytes()}, font_info)[0]
    file = Path(override) if override else find_pinned_font(root, spec['sha256'], spec['filename'])
    if not file or not file.is_file():
        raise EmojiFailure('emoji_font_missing', filename=spec['filename'], setting='EMOJI_FONT_FILE')
    data = file.read_bytes()
    if hashlib.sha256(data).hexdigest() != spec['sha256']:
        raise EmojiFailure('emoji_font_hash_mismatch')
    data, aliases = portable_font(data)
    digest = hashlib.sha256(data).hexdigest()
    if aliases:
        file = find_pinned_font(root, digest, 'Twemoji.Pipeline.ttf')
        if file is None:
            file = publish(data, 'Twemoji.Pipeline.ttf', {'version': 1, 'keycap_ligature_aliases': aliases, 'artwork_changed': False})
        elif hashlib.sha256(file.read_bytes()).hexdigest() != digest:
            raise EmojiFailure('emoji_font_hash_mismatch')
    info = font_info(file)
    provenance = {'source': 'fixed_emoji', **spec, 'upstream_sha256': spec['sha256'], 'sha256': digest,
                  'adaptation': {'version': 1, 'keycap_ligature_aliases': aliases, 'artwork_changed': False}}
    license_info = {key: value for key, value in info['license'].items() if key != 'cause'}
    return {**info, 'file': str(file.resolve()), 'sha256': digest, 'source': 'fixed_emoji',
            'provenance': provenance, 'license': {**license_info, 'status': 'verified',
                'kind': 'CC-BY-4.0 / Apache-2.0', 'source': 'pinned_release', 'url': spec['license_url'],
                'attribution': spec['attribution']}}


@lru_cache(maxsize=4)
def _font(data):
    try:
        import uharfbuzz as hb
    except ImportError:
        raise EmojiFailure('emoji_shaping_unavailable', dependency='uharfbuzz') from None
    font = TTFont(io.BytesIO(data))
    if 'COLR' not in font or font['COLR'].version != 0 or 'CPAL' not in font:
        raise EmojiFailure('unsupported_emoji_font_format', expected='COLRv0/CPAL')
    names = font.getGlyphOrder()
    layers, palette = font['COLR'].ColorLayers, font['CPAL'].palettes[0]
    hb_font = hb.Font(hb.Face(data))
    hb_font.scale = (font['head'].unitsPerEm,) * 2
    # 仅栅格化副本用私用码点索引轮廓；导出嵌入同一兼容字面与原文。
    cmap = CmapSubtable.newSubtable(12)
    cmap.platformID, cmap.platEncID, cmap.language = 3, 10, 0
    cmap.cmap = {0xf0000 + index: name for index, name in enumerate(names)}
    font['cmap'].tables = [cmap]
    del font['COLR']; del font['CPAL']
    raster = io.BytesIO(); font.save(raster)
    return hb_font, names, {name: index for index, name in enumerate(names)}, layers, palette, raster.getvalue()


@lru_cache(maxsize=256)
def render_cluster(data, text, size):
    hb_font, names, indices, layers, palette, raster = _font(data)
    import uharfbuzz as hb
    buffer = hb.Buffer(); buffer.add_str(text); buffer.guess_segment_properties()
    buffer.flags = hb.BufferFlags.REMOVE_DEFAULT_IGNORABLES
    hb.shape(hb_font, buffer)
    glyphs = buffer.glyph_infos
    if len(glyphs) != 1 or glyphs[0].codepoint == 0 or names[glyphs[0].codepoint] not in layers:
        raise EmojiFailure('unsupported_emoji_sequence', text=text,
                          codepoints=[f'U+{ord(c):04X}' for c in text])
    position = buffer.glyph_positions[0]
    scale = size / hb_font.face.upem
    face = ImageFont.truetype(io.BytesIO(raster), size=size)
    pieces = []
    for layer in layers[names[glyphs[0].codepoint]]:
        mask, offset = face.getmask2(chr(0xf0000 + indices[layer.name]), anchor='ls')
        if not mask.getbbox():
            continue
        if layer.colorID == 0xffff:
            raise EmojiFailure('unsupported_emoji_foreground_color')
        color = palette[layer.colorID]
        alpha = Image.frombytes('L', mask.size, bytes(mask))
        if color.alpha != 255:
            alpha = alpha.point(lambda value: round(value * color.alpha / 255))
        image = Image.new('RGBA', alpha.size, (color.red, color.green, color.blue, 0)); image.putalpha(alpha)
        pieces.append((image, (round(offset[0] + position.x_offset * scale), round(offset[1] - position.y_offset * scale))))
    if not pieces:
        raise EmojiFailure('empty_emoji_render')
    left = min(p[0] for _, p in pieces); top = min(p[1] for _, p in pieces)
    right = max(p[0] + image.width for image, p in pieces); bottom = max(p[1] + image.height for image, p in pieces)
    image = Image.new('RGBA', (right-left, bottom-top))
    for piece, (x, y) in pieces:
        image.alpha_composite(piece, (x-left, y-top))
    box = image.getbbox()
    if not box:
        raise EmojiFailure('empty_emoji_render')
    return image.crop(box), (left+box[0], top+box[1], left+box[2], top+box[3]), position.x_advance * scale, face.getmetrics()
