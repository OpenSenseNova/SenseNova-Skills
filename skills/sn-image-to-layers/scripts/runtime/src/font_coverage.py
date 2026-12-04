"""记录可用的 Unicode 字符及 cmap 格式 14 登记的变体序列。"""
import io
import re

from fontTools.ttLib import TTFont
from fontTools.ttLib.tables._c_m_a_p import CmapSubtable
from PIL import ImageFont, features


VARIATION_SELECTORS = '\ufe00-\ufe0f\U000e0100-\U000e01ef'
SELECTOR = re.compile(f'[{VARIATION_SELECTORS}]')
TEXT_UNITS = re.compile(f'[^{VARIATION_SELECTORS}][{VARIATION_SELECTORS}]|.', re.DOTALL)


def coverage_ranges(points):
    ranges = []
    for point in sorted(points):
        if ranges and point == ranges[-1][1] + 1:
            ranges[-1][1] = point
        else:
            ranges.append([point, point])
    return ranges


def font_coverage(font):
    cmap = font.getBestCmap() or {}
    variants = {}
    for table in font['cmap'].tables:
        if table.format == 14:
            for selector, mappings in table.uvsDict.items():
                variants.setdefault(str(selector), set()).update(
                    base for base, glyph in mappings if (cmap.get(base) if glyph is None else glyph) not in (None, '.notdef'))
    return {'coverage': coverage_ranges(cmap),
            'variation_sequences': {key: coverage_ranges(points) for key, points in variants.items()}}


def covers_unit(info, unit):
    if len(unit) == 1:
        if unit.isspace():
            return True
        ranges = info['coverage']
    else:
        ranges = info.get('variation_sequences', {}).get(str(ord(unit[1])), ())
    return any(lo <= ord(unit[0]) <= hi for lo, hi in ranges)


def missing_characters(info, content):
    return sorted({unit[-1] for unit in TEXT_UNITS.findall(content) if not covers_unit(info, unit)})

class _VariationFace:
    def __init__(self, face, aliases):
        self.face, self.aliases = face, aliases

    def __getattr__(self, name):
        return getattr(self.face, name)

    def draw_text(self, text):
        return ''.join(self.aliases.get(unit, unit) for unit in TEXT_UNITS.findall(text))

    def getlength(self, text, *args, **kwargs):
        return self.face.getlength(self.draw_text(text), *args, **kwargs)

    def getbbox(self, text, *args, **kwargs):
        return self.face.getbbox(self.draw_text(text), *args, **kwargs)

    def getmask(self, text, *args, **kwargs):
        return self.face.getmask(self.draw_text(text), *args, **kwargs)

    def getmask2(self, text, *args, **kwargs):
        return self.face.getmask2(self.draw_text(text), *args, **kwargs)

    def font_variant(self, *args, **kwargs):
        return _VariationFace(self.face.font_variant(*args, **kwargs), self.aliases)


def text_face(file, size, text):
    if not SELECTOR.search(text) or features.check_feature('raqm'):
        return ImageFont.truetype(file, size=size)
    # BASIC 排版逐码点绘制。在内存副本中给实际用到的异体字形分配临时字符，保留原文本和交付字库。
    with TTFont(file, recalcTimestamp=False) as font:
        cmap = font.getBestCmap() or {}
        needed = {unit for unit in TEXT_UNITS.findall(text) if len(unit) == 2}
        glyphs = {}
        for table in font['cmap'].tables:
            if table.format == 14:
                for selector, entries in table.uvsDict.items():
                    for base, glyph in entries:
                        unit = chr(base) + chr(selector)
                        if unit in needed:
                            glyphs[unit] = cmap.get(base) if glyph is None else glyph
        aliases = {}
        unused = (cp for cp in range(0xF0000, 0x10FFFE) if cp not in cmap and (cp & 0xffff) < 0xfffe)
        mapped = dict(cmap)
        for unit, glyph in glyphs.items():
            if glyph and glyph != '.notdef':
                cp = next(unused)
                aliases[unit] = chr(cp)
                mapped[cp] = glyph
        table = CmapSubtable.newSubtable(12)
        table.platformID, table.platEncID, table.language, table.cmap = 3, 10, 0, mapped
        font['cmap'].tables = [t for t in font['cmap'].tables if (t.platformID, t.platEncID) != (3, 10)] + [table]
        data = io.BytesIO()
        font.save(data)
    data.seek(0)
    return _VariationFace(ImageFont.truetype(data, size=size), aliases)
