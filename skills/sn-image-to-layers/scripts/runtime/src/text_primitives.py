"""在最终布局位置塑形，保留 HarfBuzz 字形簇与源码关系，字效不触发拆字重排。"""
from bisect import bisect_left, bisect_right
import html
import base64
import io
from pathlib import Path

import uharfbuzz as hb
from fontTools.ttLib import TTFont
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen
from fontTools.pens.boundsPen import BoundsPen
from fontTools.misc.transform import Transform


def text_primitives(layout, fonts):
    fragments = []
    for line in layout['lines']:
        spans = line.get('style_runs') or [line]
        units = []
        matrix = Transform(*line.get('transform', [1, 0, 0, 1, 0, 0]))
        if line.get('glyph_layout'):
            offsets = {i: span.get('start', 0) for i, span in enumerate(spans)}
            pieces = []
            for glyph in line['glyph_layout']:
                index = glyph['span_index']
                span = spans[index]
                start = offsets[index]
                end = start + len(glyph['text'])
                if line['text'][start:end] != glyph['text']:
                    raise ValueError('unmapped_vertical_source')
                offsets[index] = end
                transform = matrix.transform(Transform(*glyph.get('transform', [1, 0, 0, 1, 0, 0])))
                pieces.append(dict(text=glyph['text'], x=glyph['x'], baseline=glyph['baseline'], transform=list(transform),
                                   style_runs=[{**span, **glyph, 'start': start, 'end': end, 'x_offset': 0, 'baseline_offset_px': 0, 'paint_scope_start': span.get('start', 0), 'paint_scope_end': span.get('end', len(span['text']))}]))
            units = [unit for fragment in text_primitives({'lines': pieces}, fonts) for unit in fragment['units']]
        for span in spans:
            if line.get('glyph_layout'):
                break
            resource = fonts[span['font_key']]
            data = Path(resource['file']).read_bytes()
            if span.get('emoji'):
                from emoji_font import render_cluster
                image, box, _, _ = render_cluster(data, span['text'], span['font_size_px'])
                stream = io.BytesIO()
                image.save(stream, format='PNG', optimize=True)
                x = line['x'] + span.get('x_offset', 0) + box[0]
                y = line['baseline'] + span.get('baseline_offset_px', 0) + box[1]
                start, end = span.get('start', 0), span.get('end', len(span['text']))
                markup = (f'<image data-source-start="{start}" data-source-end="{end}" data-source-token="true" '
                          f'font-family="font-{resource["sha256"]}" x="{x}" y="{y}" width="{image.width}" height="{image.height}" '
                          f'transform="matrix({" ".join(str(v) for v in matrix)})" href="data:image/png;base64,{base64.b64encode(stream.getvalue()).decode()}"/>')
                corners = [matrix.transformPoint(p) for p in [(x, y), (x+image.width, y), (x, y+image.height), (x+image.width, y+image.height)]]
                bounds = [min(p[0] for p in corners), min(p[1] for p in corners), max(p[0] for p in corners), max(p[1] for p in corners)]
                units.append(dict(start=start, end=end, token=True, tag='image', leaf=markup, ancestors=[], bounds=bounds,
                                  base_paint=dict(stroke=None, fill_opacity=1, fill_gradient=None)))
                continue
            face = hb.Face(data)
            font = hb.Font(face)
            font.scale = (face.upem, face.upem)
            axes = span.get('font_axes', {})
            font.set_variations(axes)
            with TTFont(resource['file']) as tt:
                from text_effects import font_decoration_metrics
                decoration_metrics = font_decoration_metrics(tt)
                glyphs = tt.getGlyphSet(location=axes)
                names = tt.getGlyphOrder()
                scale = span['font_size_px'] / face.upem
                x = line['x'] + span.get('x_offset', 0)
                y = line['baseline'] + span.get('baseline_offset_px', 0)
                spacing = span.get('letter_spacing_px', 0)
                word_spacing = span.get('word_spacing_px', 0)
                pieces = list(span['text']) if spacing or word_spacing else [span['text']]
                source_offset = span.get('start', 0)
                for piece in pieces:
                    buffer = hb.Buffer()
                    buffer.add_codepoints([ord(c) for c in piece])
                    buffer.guess_segment_properties()
                    features = {'kern': False, 'liga': False, 'clig': False} if len(spans) > 1 and not line.get('glyph_fallback_preserve_shaping') else {}
                    if span.get('vertical_glyph'):
                        features.update(vert=True, vrt2='vrt2' in span.get('vertical_features', ['vert', 'vrt2']))
                    hb.shape(font, buffer, features)
                    boundaries = sorted({g.cluster for g in buffer.glyph_infos} | {len(piece)})
                    for glyph, position in zip(buffer.glyph_infos, buffer.glyph_positions):
                        start = source_offset + glyph.cluster
                        end = source_offset + boundaries[boundaries.index(glyph.cluster) + 1]
                        transform = matrix.transform(Transform(scale, 0, 0, -scale,
                            x + position.x_offset * scale, y - position.y_offset * scale))
                        pen = SVGPathPen(glyphs)
                        glyphs[names[glyph.codepoint]].draw(TransformPen(pen, transform))
                        bounds_pen = BoundsPen(glyphs)
                        glyphs[names[glyph.codepoint]].draw(TransformPen(bounds_pen, transform))
                        path = pen.getCommands()
                        if path or position.x_advance:
                            decorations = {}
                            for name, (offset, thickness) in decoration_metrics.items():
                                center = y+span.get('text_decoration_offset_px', -offset*span['font_size_px'])
                                half = span.get('text_decoration_thickness_px', max(1, thickness*span['font_size_px']))/2
                                end_x = x+position.x_advance*scale+spacing
                                points = [matrix.transformPoint(p) for p in [(x, center-half), (end_x, center-half),
                                                                            (end_x, center+half), (x, center+half)]]
                                decorations[name] = dict(path='M'+' L'.join('%g %g' % p for p in points)+' Z',
                                                         bounds=[min(p[0] for p in points), min(p[1] for p in points),
                                                                 max(p[0] for p in points), max(p[1] for p in points)])
                            markup = (f'<path data-source-start="{start}" data-source-end="{end}" data-source-token="true" '
                                      f'font-family="font-{resource["sha256"]}" fill="{span["color"]}" d="{html.escape(path, quote=True)}"/>')
                            units.append(dict(start=start, end=end, token=True, tag='path', color=span['color'], leaf=markup, ancestors=[],
                                              bounds=list(bounds_pen.bounds or (x, y, x+position.x_advance*scale, y)),
                                              paint_scope=[span.get('paint_scope_start', span.get('start', 0)), span.get('paint_scope_end', span.get('end', len(span['text'])))],
                                              span_gradient=span.get('span_gradient'), local_stroke_gradient=span.get('local_stroke_gradient', False),
                                              decorations=decorations, decoration_geometry=dict(matrix=list(matrix), x=x, end_x=x+position.x_advance*scale+spacing, baseline=y), base_paint={key: span[key] for key in
                                              ('fill_opacity', 'stroke', 'text_decoration', 'fill_gradient', 'fill_pattern', 'pattern_asset', 'text_decoration_color', 'text_decoration_thickness_px', 'text_decoration_offset_px') if key in span}))
                            if 'span_gradient' in span:
                                units[-1]['base_paint']['fill_gradient'] = span['span_gradient']
                        x += position.x_advance * scale
                        y -= position.y_advance * scale
                    x += spacing + (word_spacing if piece in (' ', '\u00a0') else 0)
                    source_offset += len(piece)
        for unit in units:
            if not unit.get('span_gradient') and not unit.get('local_stroke_gradient'):
                continue
            peers = [other for other in units if other.get('paint_scope') == unit.get('paint_scope')]
            unit['paint_bounds'] = [min(u['bounds'][0] for u in peers), min(u['bounds'][1] for u in peers),
                                    max(u['bounds'][2] for u in peers), max(u['bounds'][3] for u in peers)]
        if line.get('source_boundaries'):
            mapping = line['source_boundaries']
            for unit in units:
                unit['start'] = bisect_right(mapping, unit['start'])-1
                unit['end'] = bisect_left(mapping, unit['end'])
        if not units:
            raise ValueError('empty_text_primitives')
        bounds = [min(u['bounds'][0] for u in units), min(u['bounds'][1] for u in units),
                  max(u['bounds'][2] for u in units), max(u['bounds'][3] for u in units)]
        fragments.append(dict(units=units, bounds=bounds))
    return fragments
