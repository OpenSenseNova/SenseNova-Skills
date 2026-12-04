"""为编辑器准备保留原有排版特性的首屏字体，完整字体仍用于输入新字。"""
import io

import uharfbuzz as hb
from fontTools.ttLib import TTFont

if __package__:
    from .pptx_font_subset import eligible
else:
    from pptx_font_subset import eligible


def preview_font(data, points):
    if len(data) < 131072 or not hasattr(hb, 'SubsetInput'):
        return None
    with TTFont(io.BytesIO(data), lazy=True) as font:
        # 含多地汉字字形的字体在 Chromium 中对子集会选择不同异体，保留完整字体。
        if 'GSUB' in font and font['GSUB'].table.ScriptList and any(lang.LangSysTag.strip() in {'JAN', 'KOR', 'ZHH', 'ZHT', 'ZHP'}
                                  for script in font['GSUB'].table.ScriptList.ScriptRecord for lang in script.Script.LangSysRecord):
            return None
        if not eligible(font, 'used'):
            return None
    # 编辑器保持原语言规则、变体轴和 hinting；预览不采用 PPTX 的简体化策略。
    options = hb.SubsetInput()
    options.unicode_set.update(points)
    options.flags |= hb.SubsetFlags.NO_PRUNE_UNICODE_RANGES | hb.SubsetFlags.NAME_LEGACY
    for tags in (options.name_id_set, options.name_lang_id_set, options.layout_feature_tag_set, options.layout_script_tag_set):
        tags.clear()
        tags.invert()
    try:
        compact = hb.subset(hb.Face(data), options).blob.data
    except RuntimeError:
        return None
    return compact if len(compact) < len(data) else None
