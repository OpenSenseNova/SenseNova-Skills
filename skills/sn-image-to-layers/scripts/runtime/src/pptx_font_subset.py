"""嵌入字库的字符覆盖、编辑许可与简体字形选择。"""
import io
from functools import lru_cache
from fontTools import subset
from fontTools.ttLib import TTFont

if __package__:
    from .font_embedding_rights import embedding_flags
else:
    from font_embedding_rights import embedding_flags

AUTOFIT = set(
    'oTHEZOCQSHEZLOCUSfijkdbhuxzroescpqgjy0123456789'
    '田囗他们你來們到和地对對就席我时時會来為能舰說说这這齊军同已愿既星是景民照现現理用置要軍那配里開雷露面顾'
    '个为人以個大有主些因它想意生當看着者自著裡过还进進過道還她将將年得情最样樣通即吗吧听呢品响嗎师師收断斷明眼間间际陈限除陳随際隨'
    '事前學或政斯新民沒没然特球第經谁起例別别制动動增指朝期构物确级至许诉词话该请诸诺读赶躬身都')
BASE_RANGES = [(0x20, 0x7f), (0xa0, 0x100), (0x370, 0x530), (0x1d00, 0x1d80), (0x2070, 0x20a0)]

SYMBOL_RANGES = [(0x2000, 0x2070), (0x20a0, 0x20d0), (0x2100, 0x2150), (0x2190, 0x2300),
                 (0x2460, 0x2500), (0x25a0, 0x2700), (0x3000, 0x3100), (0xff00, 0xfff0)]


@lru_cache(maxsize=2)
def editable_characters(strategy):
    points = {ord(c) for c in AUTOFIT}
    for start, end in BASE_RANGES + (SYMBOL_RANGES if strategy == 'common' else []):
        points.update(range(start, end))
    if strategy == 'common':
        for high in range(0xa1, 0xf8):
            for low in range(0xa1, 0xff):
                points.update(map(ord, bytes((high, low)).decode('gb2312', errors='ignore')))
    return frozenset(points)


def eligible(font, strategy):
    return (strategy != 'full' and (strategy == 'used' or font['maxp'].numGlyphs >= 8000)
            and not embedding_flags(font) & 0x100 and not {'COLR','SVG ','sbix','CBDT','EBDT'} & set(font.keys()))


def reduce_font(font, points):
    # 仅缩减字符覆盖，保留官方名称、轮廓和各语言布局特性。
    options = subset.Options()
    options.layout_features = ['*']
    options.name_IDs = ['*']
    options.name_languages = ['*']
    options.notdef_outline = options.glyph_names = options.legacy_kern = options.symbol_cmap = True
    options.prune_unicode_ranges = False
    subsetter = subset.Subsetter(options)
    subsetter.populate(unicodes=points)
    subsetter.subset(font)


def subset_payload(data, strategy, characters, pre_subset):
    with TTFont(io.BytesIO(data), recalcTimestamp=False) as font:
        points = set(font.getBestCmap() or {})
        cut = pre_subset or eligible(font, strategy)
        if cut:
            keep = editable_characters(strategy).union(map(ord, characters))
            if not pre_subset or points - keep:
                reduce_font(font, keep)
                output = io.BytesIO()
                font.save(output)
                data = output.getvalue()
                points = set(font.getBestCmap() or {})
        return data, cut, len(points)
