"""以同一仿射矩阵定位预览和 SVG 文字，竖排保留逐字文字节点。"""
from png_artifact import save_png
import copy
import json
import math
import os
import statistics
import unicodedata
from bisect import bisect_right
from functools import lru_cache
from pathlib import Path

from PIL import Image
from font_coverage import TEXT_UNITS, text_face
from text_layout import height_tolerance
import text_effects


def raster_size(width, height):
    """Bound actual allocations, independently of estimated layout boxes."""
    from font_resources import FontFailure
    if not all(math.isfinite(n) and n > 0 for n in (width, height)) or width * height > 32_000_000:
        raise FontFailure('text_geometry_too_large')
    size = (math.ceil(width), math.ceil(height))
    if size[0] * size[1] > 32_000_000:
        raise FontFailure('text_geometry_too_large')
    return size


@lru_cache(maxsize=1)
def _vertical_orientation_ranges():
    data = json.loads(Path(__file__).with_name('unicode-vertical-orientation.json').read_text())
    return data['ranges'], [row[0] for row in data['ranges']]


def vertical_orientation(char):
    ranges, starts = _vertical_orientation_ranges()
    code = ord(char)
    index = bisect_right(starts, code) - 1
    return ranges[index][2] if index >= 0 and code <= ranges[index][1] else 'R'


def orientation_matrix(line, convention='image_y_shear'):
    from font_resources import FontFailure
    convention = line.get('skew_convention', convention)
    if convention not in ('top_right_positive', 'image_y_shear'):
        raise FontFailure('invalid_skew_convention')
    rotation, shear = line.get('rotation_deg', 0), line.get('skew_x_deg', 0)
    if not all(math.isfinite(n) for n in (rotation, shear)) or abs(shear) % 180 == 90:
        raise FontFailure('invalid_text_transform')
    angle = math.radians(math.fmod(rotation, 360))
    skew = math.tan(math.radians(math.fmod(shear, 180)))
    if convention == 'top_right_positive':
        skew = -skew
    cosine, sine = math.cos(angle), math.sin(angle)
    return [cosine, sine, cosine*skew-sine, sine*skew+cosine, 0, 0]


def rectify_masks(line, *masks):
    """原图和预览共用逆变换，仅用于测量，不改变最终字形与角度。"""
    a, b, c, d, _, _ = orientation_matrix(line)
    if (a, b, c, d) == (1, 0, 0, 1):
        return masks
    determinant = a*d-b*c
    left, top, right, bottom = bounds([d/determinant, -b/determinant, -c/determinant, a/determinant, 0, 0], *masks[0].size)
    left, top = math.floor(left)-2, math.floor(top)-2
    size = (math.ceil(right)-left+2, math.ceil(bottom)-top+2)
    mapping = (a, c, a*left+c*top, b, d, b*left+d*top)
    return tuple(mask.transform(size, Image.Transform.AFFINE, mapping, Image.Resampling.NEAREST) for mask in masks)


def bounds(matrix, width, height):
    a, b, c, d, e, f = matrix
    points = [(a*x+c*y+e, b*x+d*y+f) for x, y in [(0, 0), (width, 0), (0, height), (width, height)]]
    return (min(x for x, _ in points), min(y for _, y in points), max(x for x, _ in points), max(y for _, y in points))


def composite(canvas, piece, matrix):
    a, b, c, d, e, f = matrix
    determinant = a*d-b*c
    inverse = (d/determinant, -c/determinant, (c*f-d*e)/determinant,
               -b/determinant, a/determinant, (b*e-a*f)/determinant)
    canvas.alpha_composite(piece.transform(canvas.size, Image.Transform.AFFINE, inverse, Image.Resampling.BICUBIC))


def ink_bounds(piece, matrix):
    """在带留边的画布测量变换后的 alpha，透明角落不参与定位或溢出判断。"""
    from font_resources import FontFailure
    left, top, right, bottom = bounds(matrix, *piece.size)
    x, y = math.floor(left)-2, math.floor(top)-2
    size = raster_size(right-x+2, bottom-y+2)
    image = Image.new('RGBA', size)
    shifted = [*matrix[:4], matrix[4]-x, matrix[5]-y]
    composite(image, piece, shifted)
    box = image.getchannel('A').getbbox()
    if box is None:
        raise FontFailure('empty_text_render')
    return (box[0]+x, box[1]+y, box[2]+x, box[3]+y)


def natural_line(line, fonts, width, height, pad=0):
    """Grow a scratch raster from measured ink if an unusual font exceeds it."""
    from font_resources import FontFailure, _render_text_exact
    # 效果留白只扩大画布，字形仍按本体墨迹定位。
    local = {**line, 'bbox': [pad, pad, width, height], 'align': 'left'}
    try:
        return _render_text_exact({'lines': [local]}, fonts, *raster_size(width+2*pad, height+2*pad), [[0]])
    except FontFailure as error:
        if str(error) != 'layout_overflow' or 'actual_size' not in error.details:
            raise
        ink_width, ink_height = error.details['actual_size']
        width, height = raster_size(max(width, ink_width+4), max(height, ink_height+4))
        local['bbox'] = [pad, pad, width, height]
        return _render_text_exact({'lines': [local]}, fonts, *raster_size(width+2*pad, height+2*pad), [[0]])


def paint_piece(paint, ink):
    """效果图与本体共用排版；返回裁剪后的效果图及其相对本体左上角的原点。"""
    box = paint.getbbox() or ink
    box = (min(box[0], ink[0]), min(box[1], ink[1]), max(box[2], ink[2]), max(box[3], ink[3]))
    return paint.crop(box), (box[0]-ink[0], box[1]-ink[1])


def offset_matrix(matrix, origin):
    a, b, c, d, e, f = matrix
    return [a, b, c, d, e+a*origin[0]+c*origin[1], f+b*origin[0]+d*origin[1]]


def local_layout(line, fonts):
    from font_resources import FontFailure
    spans = line.get('style_runs') or [line]
    vertical = line.get('writing_mode', 'horizontal-tb') != 'horizontal-tb'
    glyphs, pieces, paints = [], [], []
    pad = text_effects.padding(line)
    if vertical:
        glyph_styles = []
        if any(s.get('baseline_shift_px', 0) or s.get('vertical_align', 'baseline') != 'baseline' for s in spans):
            raise FontFailure('unsupported_vertical_inline_alignment')
        cursor = 0
        for span_index, span in enumerate(spans):
            for char in ([span['text']] if span.get('emoji') else TEXT_UNITS.findall(span['text'])):
                advance = span['font_size_px'] + span.get('letter_spacing_px', 0)
                if char in (' ','\u00a0'): advance += span.get('word_spacing_px',0)
                if char.isspace():
                    resource = fonts[span['font_key']]
                    glyphs.append({**span, 'span_index': span_index, 'text': char, 'x': 0, 'baseline': 0, 'sideways': False,
                                   'cell_y': cursor, 'advance': advance, 'font_file': resource['packaged_file'],
                                   'font_sha256': resource['sha256'], 'font_family': resource['family'], 'font_axes': {}})
                    pieces.append(Image.new('RGBA', (1, 1)))
                    glyph_styles.append(None)
                    paints.append(None)
                    cursor += advance
                    continue
                if not span.get('emoji') and (unicodedata.combining(char[0]) or char == '\u200d' or 0x590 <= ord(char[0]) <= 0x1cff):
                    raise FontFailure('unsupported_vertical_shaping')
                orientation = line.get('text_orientation', 'mixed')
                sideways = orientation == 'sideways' or (orientation == 'mixed' and not span.get('emoji') and vertical_orientation(char[0]) == 'R')
                style = {**span, 'text': char, 'letter_spacing_px': 0, 'vertical_glyph': not sideways}
                if orientation == 'mixed':
                    # 朝向由 Unicode 决定，保留 vert 字形替代，避免 vrt2 再次改变方向。
                    style['vertical_features'] = ['vert']
                # 竖列渐变在确定整列推进后绘制，以列为坐标系。
                style.pop('span_gradient', None)
                size = raster_size(span['font_size_px'] * 4 + 8, span['font_size_px'] * 4 + 8)[0]
                if style.get('stroke', {}).get('gradient'):
                    style['stroke'] = {k:v for k,v in style['stroke'].items() if k != 'gradient'}
                glyph_styles.append((style, size))
                local = {**style, 'bbox': [0, 0, size, size], 'align': 'left'}
                image, rows = natural_line(local, fonts, size, size, pad)
                box = image.getbbox()
                row = rows[0]
                paint = row.pop('_paint_image', None)
                paints.append(paint_piece(paint, box) if paint else None)
                image = image.crop(box)
                glyph = {**row['style_runs'][0], 'span_index': span_index, 'text': char, 'x': row['x']-box[0], 'baseline': row['baseline']-box[1],
                         'sideways': sideways, 'cell_y': cursor, 'advance': advance}
                glyphs.append(glyph)
                pieces.append(image)
                cursor += advance
        if not pieces:
            raise FontFailure('empty_text_render')
        cross = max(p.height if g['sideways'] else p.width for p, g in zip(pieces, glyphs))
        start = min(0, min(g['cell_y'] for g in glyphs))
        extent = max(g['cell_y'] + (p.width if g['sideways'] else p.height) for p, g in zip(pieces, glyphs))
        local_image = Image.new('RGBA', raster_size(cross, extent-start))
        span_extents = {}
        for g, p in zip(glyphs, pieces):
            top = g['cell_y']-start
            bottom = top+(p.width if g['sideways'] else p.height)
            prev = span_extents.get(g['span_index'], (top,bottom))
            span_extents[g['span_index']] = (min(top,prev[0]),max(bottom,prev[1]))
        for index, (piece, glyph) in enumerate(zip(pieces, glyphs)):
            matrix = ([0, 1, -1, 0, (cross+piece.height)/2, glyph['cell_y']-start] if glyph['sideways'] else
                      [1, 0, 0, 1, (cross-piece.width)/2, glyph['cell_y']-start])
            glyph['transform'] = matrix
            span = spans[glyph['span_index']]
            gradient = span.get('span_gradient',line.get('fill_gradient'))
            outline = (span.get('stroke') or {}).get('gradient')
            if (gradient or outline) and glyph_styles[index] and not glyph.get('emoji'):
                style, size = glyph_styles[index]
                style = dict(style)
                a,b,c,d,tx,ty = matrix
                def glyph_gradient(g, local_scope, field):
                    top, bottom = 0, local_image.height
                    if local_scope:
                        top, bottom = span_extents[glyph['span_index']]
                    def position(uv):
                        x = uv[0]*cross-tx
                        y = top+uv[1]*(bottom-top)-ty
                        return [a*x+b*y,c*x+d*y]
                    def relative(p):
                        return [p[0]/piece.width,p[1]/piece.height]
                    if g['type'] == 'radial':
                        center = position(g['center'])
                        radius = g['radius']*min(cross,bottom-top)
                        glyph[field] = [*center,radius]
                        return {**g,'center':relative(center),'radius':radius/min(piece.size)}
                    p,q = position(g['start']),position(g['end'])
                    glyph[field] = [*p,*q]
                    return {**g,'start':relative(p),'end':relative(q)}
                if gradient:
                    style['span_gradient'] = glyph_gradient(gradient, bool(span.get('span_gradient')), 'gradient_points')
                if outline:
                    style['stroke'] = {**span['stroke'], 'gradient':glyph_gradient(outline, span.get('local_stroke_gradient'), 'stroke_gradient_points')}
                # 得到列坐标后沿用横排分层绘制，各自着色字面和描边掩模。
                body, rows = natural_line(style, fonts, size, size, pad)
                paints[index] = paint_piece(rows[0]['_paint_image'], body.getbbox())
            composite(local_image, piece, matrix)
        if any(paints):
            # 整行效果图带 pad 留白，原点相对本体局部坐标为 (-pad, -pad)。
            paint_image = Image.new('RGBA', raster_size(local_image.width+2*pad, local_image.height+2*pad))
            for piece, paint, glyph in zip(pieces, paints, glyphs):
                image, origin = paint or (piece, (0, 0))
                matrix = offset_matrix(glyph['transform'], origin)
                composite(paint_image, image, [*matrix[:4], matrix[4]+pad, matrix[5]+pad])
            line_paint = (paint_image, (-pad, -pad))
        else:
            line_paint = None
        # 样式资源沿用完整行，逐字节点另存几何，内容仍由原始行和 style_runs 管理。
        enriched = []
        for span in spans:
            resource = fonts[span['font_key']]
            enriched.append({**span, 'font_file': resource['packaged_file'], 'font_sha256': resource['sha256'],
                             'font_family': resource['family'], 'font_coverage': resource['coverage'],
                             'font_axes': {tag: span['font_weight'] if tag == 'wght' else values[1] for tag, values in resource['axes'].items()},
                             'font_source': resource['source'], 'requested_font_family': resource.get('requested_font_family', span['font_family']),
                             'font_substitution': resource.get('font_substitution')})
        fields = ('span_index', 'text', 'x', 'baseline', 'sideways', 'vertical_glyph', 'vertical_features', 'cell_y', 'advance', 'transform','gradient_points','stroke_gradient_points')
        row = {**line, 'x': 0, 'baseline': 0, 'style_runs': enriched,
               'glyph_layout': [{k: g[k] for k in fields if k in g} for g in glyphs]}
        if line_paint:
            row['_paint'] = line_paint
    else:
        local_width, local_height = raster_size(
            sum(len(s['text']) * (s['font_size_px']*2+abs(s.get('letter_spacing_px', 0)))
                + (s['text'].count(' ')+s['text'].count('\u00a0'))*abs(s.get('word_spacing_px',0)) for s in spans)+8,
            max(s['font_size_px'] for s in spans)*4+2*max(abs(s.get('baseline_shift_px', 0)) for s in spans)+8)
        local = {**line, 'bbox': [0, 0, local_width, local_height], 'align': 'left'}
        local.pop('ink_bbox', None); local.pop('baseline_y', None)
        local.pop('render_offset_px', None)
        image, rows = natural_line(local, fonts, local_width, local_height, pad)
        ink = image.getbbox()
        local_image = image.crop(ink)
        row = {**rows[0], 'bbox': line['bbox'], 'align': line.get('align', 'left')}
        row['x'] -= ink[0]; row['baseline'] -= ink[1]
        row.pop('_image', None)
        paint = row.pop('_paint_image', None)
        if paint:
            row['_paint'] = paint_piece(paint, ink)
            if line.get('fill_gradient'):
                # SVG 渐变以同一本体框写入局部坐标。
                row['gradient_box'] = [0, 0, local_image.width, local_image.height]
    return local_image, row


def normalize_candidate_sizes(text, fonts):
    """候选先按真实字高校正字号；段落共用比例，不用字宽反推字号。"""
    from text_layout import paragraph_groups
    fitted = copy.deepcopy(text)
    for group in paragraph_groups(fitted['lines']):
        lines = [fitted['lines'][i] for i in group]
        if any(not l.get('normalize_candidate_size') or 'ink_bbox' not in l
               or l.get('content_status') == 'partial'
               or l.get('writing_mode', 'horizontal-tb') != 'horizontal-tb'
               or abs(l.get('rotation_deg', 0) / 90 - round(l.get('rotation_deg', 0) / 90)) > 1e-6 for l in lines):
            continue
        ratios = []
        for line in lines:
            piece, _ = local_layout(line, fonts)
            cross = 2 if round(line.get('rotation_deg', 0) / 90) % 2 else 3
            ratios.append(line['ink_bbox'][cross] / piece.height)
        scale = statistics.median(ratios)
        if not .5 <= scale <= 2:
            continue
        for line in lines:
            line['candidate_size_adjustment'] = {'method': 'paragraph_ink_height', 'scale': scale}
            for span in [line, *line.get('style_runs', [])]:
                span['requested_font_size_px'] = span['font_size_px']
                span['font_size_px'] *= scale
                span['baseline_shift_px'] = span.get('baseline_shift_px', 0) * scale
    return fitted


def fit_joint_tracking(text, fonts):
    """字号/款式改变后按原墨迹宽度联动字距，字形不拉伸，并检查相邻字形碰撞。"""
    from font_resources import tracking_delta, _ink_bounds, _supports_tracking
    fitted = copy.deepcopy(text)
    for line in fitted['lines']:
        if (not line.get('joint_size_tracking') or 'ink_bbox' not in line
                or line.get('content_status') == 'partial'
                or line.get('writing_mode', 'horizontal-tb') != 'horizontal-tb'
                or not all(_supports_tracking(c) for c in TEXT_UNITS.findall(line['text']))):
            continue
        line.pop('joint_tracking_rejected', None)
        piece, _ = local_layout(line, fonts)
        matrix = orientation_matrix(line, fitted.get('skew_convention', 'image_y_shear'))
        box = ink_bounds(piece, matrix)
        axis = 0 if abs(matrix[0]) >= abs(matrix[1]) else 1
        delta = tracking_delta(line, box[axis+2]-box[axis], line['ink_bbox'][axis+2], abs(matrix[axis]))
        if delta is None or delta >= 0:
            continue
        pen, previous, safe = 0., None, True
        ordinal = 0
        for span in line.get('style_runs') or [line]:
            resource = fonts[span['font_key']]
            face = text_face(resource['file'], span['font_size_px'], span['text'])
            if resource['axes']:
                face.set_variation_by_axes([span['font_weight'] if tag == 'wght' else values[1] for tag, values in resource['axes'].items()])
            for char in ([span['text']] if span.get('emoji') else TEXT_UNITS.findall(span['text'])):
                ink = _ink_bounds(face, char)
                if ink:
                    left, right = pen+ink[0], pen+ink[2]
                    if previous:
                        gap = left-previous[0]
                        if gap+delta*(ordinal-previous[1]) < min(0, gap)-.5:
                            safe = False
                    previous = (right, ordinal)
                pen += face.getlength(char)+span.get('letter_spacing_px', 0)+(span.get('word_spacing_px',0) if char in (' ','\u00a0') else 0)
                ordinal += 1
        if not safe:
            line['joint_tracking_rejected'] = 'glyph_collision'
            continue
        for span in line.get('style_runs') or [line]:
            span['letter_spacing_px'] = span.get('letter_spacing_px', 0)+delta
        line['tracking_fit'] = True
        line['joint_tracking_delta_px'] = delta
        line['joint_tracking_fraction'] = abs(delta)*(len(TEXT_UNITS.findall(line['text']))-1)*abs(matrix[axis])/(box[axis+2]-box[axis])
    return fitted


def render_geometry(text, fonts, width, height, output):
    from font_resources import FontFailure, tracking_delta
    from text_layout import paragraph_groups
    repair_limit = int(os.environ.get('TEXT_LAYOUT_MAX_REPAIRS', '3'))
    if repair_limit < 0:
        raise FontFailure('invalid_layout_repair_limit')
    lines = copy.deepcopy(text['lines'])
    prepared = []
    for line in lines:
        piece, row = local_layout(line, fonts)
        row.pop('_paint', None)
        convention = line.get('skew_convention', text.get('skew_convention', 'image_y_shear'))
        matrix = orientation_matrix(line, convention)
        box = ink_bounds(piece, matrix)
        prepared.append({'piece': piece, 'row': row, 'matrix': matrix, 'box': box, 'skew_convention': convention})
    canvas = Image.new('RGBA', (width, height))
    rendered = [None]*len(lines)
    repairs = int(any(l.get('inline_size_adjustments') for l in lines))
    for group in paragraph_groups(lines):
        can_repair = repairs < repair_limit
        scale = 1
        partial = any(lines[i].get('content_status') == 'partial' for i in group)
        def target_box(index):
            line = lines[index]
            # partial 的墨迹框只描述可见片段，不用它反推整行字号。
            return line['bbox'] if partial else line.get('ink_bbox', line['bbox'])

        def paragraph_diagnostics(fit):
            # 只在失败时整理已有测量，不重复渲染；区分超框行与缩小后受损行。
            measurements = []
            for i in group:
                extent = [prepared[i]['box'][axis+2]-prepared[i]['box'][axis] for axis in (0, 1)]
                target = target_box(i)
                tolerance = min(2, max(.5, lines[i]['font_size_px']*.1))
                measurements.append({'line_index': i, 'text': lines[i]['text'], 'actual_size': extent,
                                     'target_size': target[2:],
                                     'overflow_dimensions': [name for axis, name in enumerate(('width', 'height'))
                                                             if extent[axis]*scale > target[axis+2]+tolerance],
                                     'size_after_shared_scale': [round(v*fit, 3) for v in extent]})
            return {'line_index_unit': 'zero_based', 'paragraph_lines': measurements,
                    'overflow_line_indices': [m['line_index'] for m in measurements if m['overflow_dimensions']]}

        # 先按与行进方向垂直的尺寸统一段落字号；行进方向的轻微差异由字距处理。
        for index in group:
            line, item = lines[index], prepared[index]
            target = target_box(index)
            cross = 1 if abs(item['matrix'][0]) >= abs(item['matrix'][1]) else 0
            extent = item['box'][cross+2]-item['box'][cross]
            tolerance = min(2, max(.5, line['font_size_px']*.1))
            scale = min(scale, (target[cross+2]+tolerance)/max(extent, 1))
        if not can_repair:
            scale = 1
        for index in group:
            line, item = lines[index], prepared[index]
            target = target_box(index)
            tolerance = min(2, max(.5, line['font_size_px']*.1))
            axis = 0 if abs(item['matrix'][0]) >= abs(item['matrix'][1]) else 1
            extent = (item['box'][axis+2]-item['box'][axis])*scale
            difference = target[axis+2]-extent
            delta = tracking_delta(line, extent, target[axis+2], abs(item['matrix'][axis])*max(scale, .01))
            if not partial and can_repair and not line.get('tracking_fit') and delta is not None:
                trial = copy.deepcopy(line)
                for span in trial.get('style_runs') or [trial]:
                    span['letter_spacing_px'] = span.get('letter_spacing_px', 0)+delta
                piece, row = local_layout(trial, fonts)
                row.pop('_paint', None)
                box = ink_bounds(piece, item['matrix'])
                if abs((box[axis+2]-box[axis])*scale-target[axis+2]) < abs(difference):
                    item.update(piece=piece, row=row, box=box, tracking_delta_px=delta)
        fit = min([scale]+[(target_box(i)[axis+2]+min(2, max(.5, lines[i]['font_size_px']*.1)))
                          /max(prepared[i]['box'][axis+2]-prepared[i]['box'][axis], 1) for i in group for axis in (0, 1)])
        if not partial and len(group) > 1 and fit < scale:
            for index in group:
                item, target = prepared[index], target_box(index)
                axis = 0 if abs(item['matrix'][0]) >= abs(item['matrix'][1]) else 1
                extent = item['box'][axis+2]-item['box'][axis]
                if abs(extent*scale-target[axis+2]) <= 2 and target[axis+2]-extent*fit > 2:
                    raise FontFailure('layout_overflow', line_index=index, dimensions=['width'],
                                      constraint='paragraph_width_coupling', required_scale=fit,
                                      harmed_line_index=index, **paragraph_diagnostics(fit))
        for index in group:
            line, item = lines[index], prepared[index]
            target = target_box(index)
            tolerance = min(2, max(.5, line['font_size_px']*.1))
            extent = [item['box'][axis+2]-item['box'][axis] for axis in (0, 1)]
            dimensions = [name for axis, name in enumerate(('width', 'height')) if extent[axis] > target[axis+2]+tolerance]
            details = {'line_index': index, 'dimensions': dimensions, 'actual_size': extent,
                       'target_size': target[2:], 'required_scale': round(fit, 6)}
            if fit < (.90 if partial else .85) or fit < 1 and not can_repair:
                raise FontFailure('layout_overflow', **details, **paragraph_diagnostics(fit))
            cross = 1 if abs(item['matrix'][0]) >= abs(item['matrix'][1]) else 0
            # 宽度驱动的缩小不能明显损失原本匹配的字高（旋转文字使用相应横向尺寸）。
            if not partial and 'ink_bbox' in line and fit < scale and extent[cross]*fit < target[cross+2]*.9-tolerance:
                raise FontFailure('layout_overflow', **details, constraint='cross_axis_underfill', **paragraph_diagnostics(fit))
        scale = fit
        repairs += int(scale < 1 or any('tracking_delta_px' in prepared[i] for i in group))
        for index in group:
            line, item = lines[index], prepared[index]
            piece, row = item['piece'], item['row']
            target = line.get('ink_bbox', line['bbox'])
            tolerance = min(2, max(.5, line['font_size_px']*.1))
            matrix = [v*scale for v in item['matrix']]
            left, top, right, bottom = ink_bounds(piece, matrix)
            align = 0 if partial else {'left': 0, 'center': .5, 'right': 1}[line.get('align', 'left')]
            matrix[4] = target[0]-left+max(0, target[2]-(right-left))*align
            matrix[5] = target[1]-top
            offset = line.get('render_offset_px', [0, 0])
            matrix[4] += offset[0]; matrix[5] += offset[1]
            box = ink_bounds(piece, matrix)
            cross = 1 if abs(matrix[0]) >= abs(matrix[1]) else 0
            if line.get('candidate_size_adjustment') and box[cross+2]-box[cross] < target[cross+2]-height_tolerance(target[cross+2]):
                raise FontFailure('layout_underfill', line_index=index, dimensions=[('width', 'height')[cross]],
                                  constraint='candidate_height_preservation', ink_bounds=list(box), target_size=target[2:])
            dx = max(0, -box[0])-max(0, box[2]-width)
            dy = max(0, -box[1])-max(0, box[3]-height)
            if max(abs(dx), abs(dy)) > tolerance or box[2]-box[0] > width or box[3]-box[1] > height:
                raise FontFailure('layout_overflow', line_index=index, dimensions=['canvas'],
                                  ink_bounds=list(box), canvas_size=[width, height])
            matrix[4] += dx; matrix[5] += dy
            composite(canvas, piece, matrix)
            box = ink_bounds(piece, matrix)
            row.update(transform=matrix, skew_convention=item['skew_convention'], local_canvas=list(piece.size), layout_content=line['text'],
                       rendered_ink_bbox=[box[0], box[1], box[2]-box[0], box[3]-box[1]],
                       layout_adjustment={'method': 'affine_ink_fit', 'scale': scale,
                                          'tracking_delta_px': item.get('tracking_delta_px', 0)})
            rendered[index] = row
    if not canvas.getbbox():
        raise FontFailure('empty_text_render')
    save_png(canvas, output, optimize=True)
    return {'content': text['content'], 'lines': rendered, 'index_unit': 'unicode_codepoint',
            'inferred_ranges': text.get('inferred_ranges', []), 'coordinate_system': 'crop_pixels', 'layout_version': 5,
            'layout_repairs': repairs, 'layout_repair_limit': repair_limit,
            'reconstruction_status': 'estimated', 'visual_validation': 'unverified', 'preview_status': 'current'}
