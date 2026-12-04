"""Render planned text at its natural size, growing only the output viewport."""
from png_artifact import save_png
import math

from PIL import Image

from text_effects import shadow_extent, shadow_image, with_opacity
from text_geometry import local_layout, orientation_matrix, ink_bounds, composite, raster_size, offset_matrix
from text_layout import paragraph_groups


def render_text_bounds(text, fonts, width, height, output, window):
    from font_resources import FontFailure
    prepared = []
    for line in text['lines']:
        piece, row = local_layout(line, fonts)
        matrix = orientation_matrix(line, text.get('skew_convention', 'image_y_shear'))
        prepared.append((piece, row, matrix))

    reference_baselines = {}
    for group in paragraph_groups(text['lines']):
        reference = max(prepared[i][1]['baseline'] for i in group)
        for i in group:
            reference_baselines[i] = reference

    required = [0, 0, width, height]
    positioned = []
    for index, (line, (piece, row, matrix)) in enumerate(zip(text['lines'], prepared)):
        anchor = line.get('ink_bbox', line['bbox'])
        left, top, right, bottom = ink_bounds(piece, matrix)
        align = 0 if line.get('content_status') == 'partial' else {'left': 0, 'center': .5, 'right': 1}[line.get('align', 'left')]
        matrix[4] = anchor[0]-left+(anchor[2]-(right-left))*align
        matrix[5] = anchor[1]-top
        horizontal = not line.get('rotation_deg') and not line.get('skew_x_deg') and line.get('writing_mode', 'horizontal-tb') == 'horizontal-tb'
        if horizontal:
            baseline = line.get('baseline_y', anchor[1]+(row['baseline'] if 'ink_bbox' in line else reference_baselines[index]))
            matrix[5] = baseline-row['baseline']
        box = ink_bounds(piece, matrix)
        # 效果图与本体共用定位矩阵；阴影在页面坐标中生成，只扩大输出范围。
        paint = row.pop('_paint', None)
        if paint:
            visual = (paint[0], offset_matrix(matrix, paint[1]))
            visible = ink_bounds(*visual)
        else:
            visual, visible = None, box
        extent = [min(box[0], visible[0]), min(box[1], visible[1]), max(box[2], visible[2]), max(box[3], visible[3])]
        for shadow in line.get('text_shadow', []):
            shadow_box = shadow_extent(visible, shadow)
            extent = [min(extent[0], shadow_box[0]), min(extent[1], shadow_box[1]),
                      max(extent[2], shadow_box[2]), max(extent[3], shadow_box[3])]
        required = [min(required[0], math.floor(extent[0])), min(required[1], math.floor(extent[1])),
                    max(required[2], math.ceil(extent[2])), max(required[3], math.ceil(extent[3]))]
        positioned.append((piece, row, matrix, box, visual, extent))

    # 完整保存字形；页面越界由调用方记录，整图合成只显示页内交集。
    ink = [min(item[3][0] for item in positioned), min(item[3][1] for item in positioned),
           max(item[3][2] for item in positioned), max(item[3][3] for item in positioned)]
    size = raster_size(required[2]-required[0], required[3]-required[1])
    image = Image.new('RGBA', size)
    rendered = []
    effects = None
    faded_ink = False
    for line, (piece, row, matrix, box, visual, extent) in zip(text['lines'], positioned):
        matrix[4] -= required[0]; matrix[5] -= required[1]
        shadows = line.get('text_shadow', [])
        opacity = line.get('opacity', 1)
        if visual or shadows or opacity != 1:
            relative = [extent[0]-required[0], extent[1]-required[1], extent[2]-required[0], extent[3]-required[1]]
            effects = relative if effects is None else [min(effects[0], relative[0]), min(effects[1], relative[1]),
                                                         max(effects[2], relative[2]), max(effects[3], relative[3])]
            source, transform = visual or (piece, matrix)
            if visual:
                transform[4] -= required[0]; transform[5] -= required[1]
            layer = Image.new('RGBA', size)
            composite(layer, source, transform)
            # CSS 列表首项在最上层；每行阴影位于本行文字之下。
            target = image if opacity == 1 else Image.new('RGBA', size)
            for shadow in reversed(shadows):
                target.alpha_composite(shadow_image(layer, shadow))
            target.alpha_composite(layer)
            if opacity != 1:
                faded_ink |= target.getbbox() is not None
                image.alpha_composite(with_opacity(target, opacity))
            row['effect_ink_bbox'] = [extent[0]-required[0], extent[1]-required[1], extent[2]-extent[0], extent[3]-extent[1]]
        else:
            composite(image, piece, matrix)
        for key in ('bbox', 'ink_bbox'):
            if key in row:
                row[key] = [row[key][0]-required[0], row[key][1]-required[1], *row[key][2:]]
        if 'baseline_y' in row:
            row['baseline_y'] -= required[1]
        row.update(transform=matrix, local_canvas=list(piece.size), layout_content=row['text'],
                   rendered_ink_bbox=[box[0]-required[0], box[1]-required[1], box[2]-box[0], box[3]-box[1]],
                   layout_adjustment={'method': 'expand_viewport', 'scale': 1, 'tracking_delta_px': 0})
        rendered.append(row)
    if not image.getbbox() and not faded_ink:
        raise FontFailure('empty_text_render')
    if output:
        save_png(image, output, optimize=True)
    result_effects = {'effect_bounds': effects} if effects else {}
    return {**result_effects, 'content': text['content'], 'lines': rendered, 'index_unit': 'unicode_codepoint',
            'inferred_ranges': text.get('inferred_ranges', []), 'coordinate_system': 'crop_pixels',
            'layout_version': 6, 'layout_repairs': 0, 'output_bounds': required,
            'ink_bounds': [value-required[i % 2] for i, value in enumerate(ink)],
            'reconstruction_status': 'estimated', 'visual_validation': 'unverified', 'preview_status': 'current'}
