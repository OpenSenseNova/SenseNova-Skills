"""用可分离的原图字形校正行内字号；显式字号仅在拟合失败后补测。"""
import copy
import math
import re

import numpy as np
from PIL import Image
from text_layout import foreground_mask, paragraph_groups


def fit_inherited_sizes(text, fonts, source, include_explicit=False):
    from text_geometry import local_layout, rectify_masks
    fitted = copy.deepcopy(text)
    with Image.open(source) as image:
        for line in fitted['lines']:
            spans = line.get('style_runs', [])
            if (len(spans) < 2 or (not include_explicit and not any(s.get('font_size_inherited') for s in spans))
                    or line.get('source_size_repaired') or line.get('content_status') == 'partial'
                    or line.get('writing_mode', 'horizontal-tb') != 'horizontal-tb'
                    or not re.fullmatch(r'[A-Z0-9 ]+', line['text'])):
                continue
            x, y, w, h = line['bbox']
            region = (max(0, math.floor(x)-2), max(0, math.floor(y)-2),
                      min(image.width, math.ceil(x+w)+2), min(image.height, math.ceil(y+h)+2))
            mask = foreground_mask(image, [line], region)
            geometry = {**line, 'skew_convention': line.get('skew_convention', text.get('skew_convention', 'image_y_shear'))}
            mask, = rectify_masks(geometry, mask)
            pixels = np.asarray(mask) >= 128
            active = pixels.any(axis=0)
            transitions = np.diff(np.r_[False, active, False].astype(int))
            parts = list(zip(np.flatnonzero(transitions == 1), np.flatnonzero(transitions == -1)))
            indices = [i for i, c in enumerate(line['text']) if c != ' ']
            # 只有投影分段数与已识别字符完全一致才建立映射，连笔、噪声等不猜测。
            if len(parts) != len(indices) or any(b-a < 2 for a, b in parts):
                continue
            boxes = {}
            for index, (a, b) in zip(indices, parts):
                rows = np.flatnonzero(pixels[:, a:b].any(axis=1))
                boxes[index] = (int(rows[0]), int(rows[-1])+1)
            heights = []
            for span in spans:
                members = [boxes[i] for i in range(span['start'], span['end']) if i in boxes]
                heights.append(max(b for _, b in members)-min(a for a, _ in members) if members else 0)
            anchors = [i for i, s in enumerate(spans) if (include_explicit or not s.get('font_size_inherited')) and heights[i] >= 4]
            if not anchors:
                continue
            anchor = max(anchors, key=lambda i: heights[i])
            def rendered_height(span):
                piece, _ = local_layout({**span, 'text': span['text'].strip(), 'bbox': line['bbox']}, fonts)
                return piece.height
            anchor_height = rendered_height(spans[anchor])
            records = []
            for i, span in enumerate(spans):
                if (i == anchor or (not include_explicit and not span.get('font_size_inherited')) or heights[i] < 4
                        or span.get('baseline_shift_px') or (not include_explicit and span['font_key'] == spans[anchor]['font_key'])):
                    continue
                actual = rendered_height(span)
                target = anchor_height * heights[i] / heights[anchor]
                ratio = target / actual
                if not .70 <= ratio <= 1.30 or abs(actual-target) <= 2:
                    continue
                before = span['font_size_px']
                span['font_size_px'] *= ratio
                records.append({'run': i, 'before': before, 'after': span['font_size_px'],
                                'source_height': heights[i], 'anchor_source_height': heights[anchor],
                                'rendered_height': actual, 'target_height': target})
            if records:
                line['inline_size_adjustments'] = records
    # 行内相对字高校正后，整段再统一匹配原图字高，避免继承的错误主字号仍撑出画布。
    for group in paragraph_groups(fitted['lines']):
        if any(fitted['lines'][i].get('inline_size_adjustments') for i in group):
            for i in group:
                fitted['lines'][i]['normalize_candidate_size'] = True
    return fitted
