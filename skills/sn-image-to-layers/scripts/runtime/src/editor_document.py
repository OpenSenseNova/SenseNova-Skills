"""Editable drafts over immutable generation scenes, shared by HTTP and PPTX."""
import copy
import base64
import hashlib
import json
import math
from pathlib import Path
import re
import xml.etree.ElementTree as ET
import unicodedata

import uharfbuzz as hb

try:
    from .editor_source import effective_scene
    from .vertical_text import vertical_block, block_text, edit_vertical_block
    from .font_assets import layer_fonts
    from .editor_text_effects import apply_effects, validate_effects
    from .editor_graphic_parts import part_styles, validate_parts
except ImportError:
    from editor_source import effective_scene
    from vertical_text import vertical_block, block_text, edit_vertical_block
    from font_assets import layer_fonts
    from editor_text_effects import apply_effects, validate_effects
    from editor_graphic_parts import part_styles, validate_parts


def asset(run, name):
    path = (Path(run) / name).resolve()
    if not path.is_relative_to(Path(run).resolve()):
        raise ValueError('Asset escapes generation directory')
    return path


def load_scenes(run):
    index = json.loads((Path(run) / 'scenes.json').read_text())
    return [json.loads(asset(run, item['manifest']).read_text()) for item in index['scenes']]


def text_slots(root):
    """Keep rich runs and positioned spans; edits replace text, never SVG markup."""
    def walk(element):
        if element.text is not None and (element.text.strip() or not len(element)):
            yield element, 'text'
        for child in element:
            yield from walk(child)
            if child.tail and child.tail.strip():
                yield child, 'tail'
    for element in root.iter():
        if element.tag.split('}')[-1] == 'text':
            yield from walk(element)


def text_blocks(root):
    """逐字定位的同一标注组与普通 text 都作为独立文本块。"""
    def walk(node):
        tag = node.tag.split('}')[-1]
        if tag == 'text' or node.get('data-decorated-line')=='true' or (tag == 'g' and node.get('aria-label') is not None and node.findall('.//{*}text')):
            yield node
        else:
            for child in node:
                yield from walk(child)
    return list(walk(root))


def upright_column(block):
    glyphs = list(block)
    if not block.get('aria-label') or len(glyphs) < 2:
        return False
    return all(n.tag.endswith('}text') and 'vert' in n.get('style','') and
               re.fullmatch(r'matrix\(1 0 0 1 [-+.\d]+ [-+.\d]+\)', n.get('transform','')) and
               len(n) == 1 and n[0].tag.endswith('}tspan') and not len(n[0]) for n in glyphs)


def reflow_column(block):
    glyphs = list(block)
    values = [g[0].text or '' for g in glyphs]
    if ''.join(values) == block.get('aria-label') or any('\n' in v or '\r' in v for v in values):
        return
    origin = [float(n.get('transform')[7:-1].split()[-1]) for n in glyphs]
    step = (origin[-1]-origin[0])/(len(glyphs)-1)
    if step <= 0:
        return
    index = 0
    for glyph, value in zip(glyphs, values):
        block.remove(glyph)
        for char in value:
            node = copy.deepcopy(glyph)
            node[0].text = char
            pos = origin[index] if index < len(origin) else origin[-1] + step*(index-len(origin)+1)
            node.set('transform', glyph.get('transform').rsplit(' ',1)[0]+f' {pos:g})')
            block.append(node)
            index += 1
    block.set('aria-label',''.join(values))


def svg_root(run, layer):
    source = asset(run, layer['svg']).read_text()
    if '<!DOCTYPE' in source or '<!ENTITY' in source:
        raise ValueError('Unsupported SVG XML declarations')
    return editable_content_root(ET.fromstring(source), layer)


def editable_content_root(root, layer):
    if layer.get('editableKind') != 'content':
        return root
    root.set('data-content-editor', 'true')
    for index, line in enumerate(layer['textContent']['lines']):
        group = next((g for g in root.iter() if g.get('data-content-index') == str(index)), None)
        if group is None:
            raise ValueError('Content source and SVG differ')
        if line.get('native_group'):
            group[:] = []
            group.set('data-content-readonly', 'true')
        elif line.get('native_markup'):
            wrapper = ET.fromstring('<svg xmlns="http://www.w3.org/2000/svg">'+line['native_markup']+'</svg>')
            group[:] = list(wrapper)
        else:
            group.set('data-content-readonly', 'true')
    return root


def initial_state(run, scene, roots=None):
    items = []
    for layer in scene['layers']:
        crop, placement = layer['crop'], layer.get('placement') or layer['crop']
        item = dict(id=layer['boxId'], x=placement['x'], y=placement['y'],
                    width=placement.get('width', crop['width']), height=placement.get('height', crop['height']), z=layer['z_index'],
                    visible=True, locked=False, opacity=1, style={})
        if layer.get('editableKind') == 'text' or (layer.get('editableKind') == 'content' and any(l.get('native_markup') for l in layer['textContent']['lines'])):
            item['text'] = [getattr(e, field) or '' for e, field in text_slots(roots[layer['boxId']] if roots is not None else svg_root(run, layer))]
        items.append(item)
    return dict(version=2, canvasWidth=scene['canvas']['width'], canvasHeight=scene['canvas']['height'],
                background='checker', layout='original', items=items)


def number(value, minimum, maximum):
    return type(value) in (int, float) and math.isfinite(value) and minimum <= value <= maximum


def validate_style(style, allowed):
    if not isinstance(style, dict) or set(style) - allowed:
        raise ValueError('Unsupported layer style')
    for name, setting in style.items():
        if name in ('fill', 'stroke') and (not isinstance(setting, str) or not re.fullmatch(r'#[0-9a-fA-F]{6}|none', setting) and not (name == 'fill' and re.fullmatch(r'url\(#[A-Za-z_][\w.-]*\)', setting))):
            raise ValueError('Colors must be #RRGGBB or none')
        if name == 'fontFamily' and (not isinstance(setting, str) or not setting.strip() or len(setting) > 200 or any(c in setting for c in ';{}<>\n\r')):
            raise ValueError('Invalid font family')
        if name in ('fontSize', 'strokeWidth') and not number(setting, 1 if name == 'fontSize' else 0, 10000):
            raise ValueError('Invalid font or stroke size')
        if name == 'fontWeight' and setting not in (400, 700):
            raise ValueError('Unsupported font weight')


def validate_state(value, initial, scene, run=None):
    if not isinstance(value, dict) or value.get('version') != 2:
        raise ValueError('Unsupported editor draft version')
    if not all(number(value.get(k), 1, 100000) for k in ('canvasWidth', 'canvasHeight')):
        raise ValueError('Invalid canvas dimensions')
    if value.get('background') not in ('checker', 'white', 'dark') or value.get('layout') not in ('original', 'tiled'):
        raise ValueError('Invalid canvas options')
    items = value.get('items')
    originals = {item['id']: item for item in initial['items']}
    kinds = {layer['boxId']: layer.get('editableKind', 'transform') for layer in scene['layers']}
    if not isinstance(items, list) or len(items) != len(originals):
        raise ValueError('Draft must contain every source layer')
    seen = set()
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get('id'), str) or item['id'] not in originals or item['id'] in seen:
            raise ValueError('Unknown or duplicate layer')
        seen.add(item['id'])
        for field, low, high in (('x', -1000000, 1000000), ('y', -1000000, 1000000),
                                 ('width', 1, 100000), ('height', 1, 100000), ('z', -1000000, 1000000), ('opacity', 0, 1)):
            if not number(item.get(field), low, high):
                raise ValueError('Invalid layer '+field)
        if any(type(item.get(field)) is not bool for field in ('visible', 'locked')):
            raise ValueError('Invalid visibility or lock')
        original_text = originals[item['id']].get('text')
        if original_text is not None:
            text = item.get('text')
            if not isinstance(text, list) or len(text) != len(original_text) or any(not isinstance(t, str) or len(t) > 20000 or any(ord(c)<32 and c not in '\n\r\t' for c in t) for t in text):
                raise ValueError('Invalid text runs')
        elif 'text' in item:
            raise ValueError('This layer has no editable text')
        style = item.get('style', {})
        allowed = {'fontFamily', 'fontSize', 'fill', 'fontWeight'} if kinds[item['id']] in ('text','content') else {'fill', 'stroke', 'strokeWidth'} if kinds[item['id']] == 'geometry' else set()
        validate_style(style, allowed)
        blocks = item.get('blocks', {})
        if not isinstance(blocks, dict) or (blocks and original_text is None):
            raise ValueError('无效文本块')
        for key, override in blocks.items():
            if not isinstance(key, str) or not re.fullmatch(r'0|[1-9][0-9]{0,5}', key) or int(key) >= len(original_text):
                raise ValueError('未知文本块')
            if not isinstance(override, dict) or set(override) - {'style', 'effects', 'text'}:
                raise ValueError('无效文本块覆盖')
            if 'text' in override and (not isinstance(override['text'], str) or len(override['text']) > 20000 or any(ord(c)<32 and c not in '\n\r' for c in override['text'])):
                raise ValueError('无效文本块内容')
            validate_style(override.get('style', {}), allowed)
            validate_effects(override.get('effects', {}))
        if 'effects' in item:
            if kinds[item['id']] not in ('text','content'):
                raise ValueError('字效仅适用于可编辑文字')
            validate_effects(item['effects'])
            if item['effects'] and run is not None:
                layer = next(l for l in scene['layers'] if l['boxId'] == item['id'])
                edit_svg(svg_root(run, layer), item, fonts=layer_fonts(run, layer, scene=scene))
        if 'parts' in item:
            if kinds[item['id']] != 'geometry':
                raise ValueError('部件编辑仅适用于图形SVG')
            validate_parts(item['parts'])
            if run is not None:
                layer = next(l for l in scene['layers'] if l['boxId'] == item['id'])
                part_styles(svg_root(run, layer), item['parts'])
    # Drop unknown fields rather than persisting arbitrary data or asset paths.
    result = {k: value[k] for k in ('version', 'canvasWidth', 'canvasHeight', 'background', 'layout')}
    if value.get('sceneRevision'):
        if not isinstance(value['sceneRevision'], str) or not re.fullmatch(r'[0-9a-f]{64}', value['sceneRevision']):
            raise ValueError('Invalid source scene revision')
        result['sceneRevision'] = value['sceneRevision']
    result['items'] = [{k: copy.deepcopy(v) for k, v in item.items() if k in ('id', 'x', 'y', 'width', 'height', 'z', 'opacity', 'visible', 'locked', 'style', 'text', 'effects', 'parts', 'blocks')} for item in items]
    return result


def verified_flow_lines(source, layer):
    layout = layer.get('textLayout') or {}
    return layout.get('lines', []) if layout.get('svgSha256') == hashlib.sha256(source.encode()).hexdigest() else []


def svg_attributes(element, parent=None):
    style = {**(parent or {}), **element.attrib}
    style.update(p.split(':', 1) for p in element.get('style', '').split(';') if ':' in p)
    return {k.strip(): v.strip() for k, v in style.items()}


def scalar(value):
    return float(value) if value is not None and re.fullmatch(r'[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?', str(value)) else None


def measurement_fonts(root, fonts):
    if fonts is None:
        fonts = {}
        for element in root.iter():
            if element.tag.split('}')[-1] == 'style':
                for family, encoded in re.findall(r'font-family:\s*["\']([^"\']+)["\'];src:url\(["\']data:font/(?:ttf|otf);base64,([A-Za-z0-9+/=]+)', element.text or ''):
                    fonts[family] = base64.b64decode(encoded, validate=True)
    else:
        fonts = {**dict(fonts.values()), **{alias:data for alias, (_,data) in fonts.items()}}
    return fonts


def text_advance(span, parent, fonts):
    style = svg_attributes(span, parent)
    family = style.get('font-family', '').strip('"\'')
    data = fonts.get(family)
    if data is None: return None
    size = float(style.get('font-size', 16))
    face = hb.Face(data)
    font = hb.Font(face)
    axes = dict((tag, float(value)) for tag, value in re.findall(r'["\']([A-Za-z0-9]{4})["\']\s*([-+\d.eE]+)', style.get('font-variation-settings', '')))
    axes.setdefault('wght', float(style.get('font-weight', 400)))
    font.set_variations(axes)
    features = {}
    if style.get('font-kerning') == 'none': features['kern'] = False
    if style.get('font-variant-ligatures') == 'none': features.update(liga=False, clig=False)
    text = span.text or ''
    if not text: return 0
    buffer = hb.Buffer(); buffer.add_str(text); buffer.guess_segment_properties()
    hb.shape(font, buffer, features)
    if any(g.codepoint == 0 for g in buffer.glyph_infos): return None
    word = style.get('word-spacing','normal')
    extra = 0 if word=='normal' else scalar(word.removesuffix('px'))
    if extra is None: return None
    return sum(g.x_advance for g in buffer.glyph_positions)/face.upem*size+float(style.get('letter-spacing', 0))*len(text)+extra*(text.count(' ')+text.count('\u00a0'))


def reflow_text(before, after, flow_lines, warnings, fonts):
    # 只有原SVG哈希对应的行记录能授权重排；沿原坐标增量移动，保留原有间距和基线。
    def lines(root):
        result = []
        def walk(element, inherited, safe=True, scale=1, offset=0):
            style = svg_attributes(element, inherited)
            transform = element.get('transform', '')
            matrix = re.fullmatch(r'matrix\(([^)]+)\)', transform)
            values = [scalar(v) for v in re.split(r'[\s,]+', matrix[1].strip())] if matrix else []
            axis_aligned = len(values) == 6 and None not in values and values[0] > 0 and values[3] > 0 and values[1] == values[2] == 0
            safe = safe and (not transform or axis_aligned)
            if axis_aligned:
                offset += scale*values[4]
                scale *= values[0]
            safe = safe and style.get('writing-mode', 'horizontal-tb') == 'horizontal-tb'
            safe = safe and style.get('direction', 'ltr') == 'ltr' and style.get('unicode-bidi', 'normal') == 'normal'
            if element.tag.split('}')[-1] == 'text':
                result.append((element, style, safe, scale, offset))
            else:
                for child in element: walk(child, style, safe, scale, offset)
        walk(root, {})
        return result

    forbidden = ('dx', 'dy', 'rotate', 'textLength', 'lengthAdjust')
    for (old, old_style, safe, scale, offset), (new, new_style, _, _, _) in zip(lines(before), lines(after)):
        old_spans, new_spans = list(old), list(new)
        if not safe or len(old_spans) < 2 or (old.text or '').strip(): continue
        if any(s.tag.split('}')[-1] != 'tspan' or len(s) or (s.tail or '').strip() for s in old_spans): continue
        if any(k in s.attrib for s in [old, *old_spans] for k in forbidden): continue
        if any(s.get('transform') or s.get('data-emoji') == 'true' for s in old_spans): continue
        if any(svg_attributes(s, old_style).get('text-anchor', 'start') != 'start' for s in old_spans): continue
        text = ''.join(s.text or '' for s in old_spans)
        x, y = scalar(old.get('x')), scalar(old.get('y'))
        if x is None or y is None: continue
        if not any(row.get('text') == text and row.get('x') == x and row.get('baseline') == y for row in flow_lines): continue
        if any(scalar(s.get('y', old.get('y'))) != y or scalar(s.get('x')) is None for s in old_spans): continue
        if any(svg_attributes(s, old_style).get('writing-mode', 'horizontal-tb') != 'horizontal-tb' or
               svg_attributes(s, old_style).get('direction', 'ltr') != 'ltr' or
               svg_attributes(s, old_style).get('unicode-bidi', 'normal') != 'normal' for s in old_spans): continue
        if any(svg_attributes(s, old_style).get('white-space') != 'pre' for s in old_spans): continue
        if any(any(c in '\n\r\t' or unicodedata.bidirectional(c) in ('R', 'AL', 'AN', 'RLE', 'RLO', 'LRE', 'LRO', 'PDF', 'LRI', 'RLI', 'FSI', 'PDI') for c in s.text or '') for s in [*old_spans, *new_spans]): continue
        if any(svg_attributes(s, old_style).get('font-feature-settings', 'normal') != 'normal' for s in old_spans): continue
        if all((s.text, svg_attributes(s, old_style)) == (n.text, svg_attributes(n, new_style)) for s, n in zip(old_spans, new_spans)): continue
        old_widths = [text_advance(s, old_style, fonts) for s in old_spans]
        new_widths = [text_advance(s, new_style, fonts) for s in new_spans]
        if None in old_widths or None in new_widths:
            warnings.append('无法用当前内嵌字体可靠测量修改后的文字，已保留原片段位置，请检查排版。')
            continue
        if any(abs(float(old_spans[i+1].get('x'))-float(s.get('x'))-old_widths[i]) > 1
               for i, s in enumerate(old_spans[:-1])): continue
        delta = 0
        for s, n, old_width, new_width in zip(old_spans, new_spans, old_widths, new_widths):
            if delta: n.set('x', format(float(s.get('x'))+delta, '.12g'))
            delta += new_width-old_width
        if scalar(after.get('width')) is not None and (float(new_spans[-1].get('x'))+new_widths[-1])*scale+offset > float(after.get('width')):
            warnings.append('修改后的文字超出原图层宽度，请缩短文字或调整字号；本次未自动缩放或换行。')


def position_line_breaks(root, slots):
    # 将显式换行展开为有基线坐标的平级 tspan，浏览器和 PPTX 读取同一份布局。
    slot_ids = {slot: i for i, slot in enumerate(slots)}
    def walk(text, inherited):
        style = svg_attributes(text, inherited)
        if text.tag.split('}')[-1] != 'text':
            for child in text:
                walk(child, style)
            return
        pieces = []
        def collect(node, local):
            if (node, 'text') in slot_ids:
                pieces.append((node.text, local, slot_ids[node, 'text']))
            for child in node:
                collect(child, svg_attributes(child, local))
                if (child, 'tail') in slot_ids:
                    pieces.append((child.tail, {k:v for k,v in local.items() if k not in ('x','y')}, slot_ids[child, 'tail']))
        collect(text, {})
        if not any('\n' in value or '\r' in value for value, _, _ in pieces):
            return
        for child in list(text):
            text.remove(child)
        text.text = None
        origin = pieces[0][1].get('x', text.get('x', '0'))
        baseline = float(pieces[0][1].get('y', text.get('y', 0)))
        line_height = float(style['data-line-height-px']) if style.get('data-line-height-px') else max(float(attrs.get('font-size', style.get('font-size', '16')).removesuffix('px'))
                          for _, attrs, _ in pieces) * 1.2
        line = 0
        for value, attrs, slot in pieces:
            for i, content in enumerate(value.replace('\r\n','\n').replace('\r','\n').split('\n')):
                # 换行后，同一行剩余的富文本片段沿用当前光标，保留各片段的颜色与字体。
                span = ET.SubElement(text, '{http://www.w3.org/2000/svg}tspan',
                                     {k:v for k,v in attrs.items() if k not in ('x','y','style','id')})
                if i:
                    line += 1
                    span.set('x', origin)
                    span.set('y', format(baseline + line * line_height, '.12g'))
                elif not line:
                    for name in ('x','y'):
                        if name in attrs:
                            span.set(name, attrs[name])
                span.set('data-editor-slot', str(slot))
                span.set('data-line-baseline', format(baseline + line * line_height, '.12g'))
                span.text = content
    walk(root, {})
    root.set('overflow', 'visible')


def update_decoration_bands(original, group, fonts, warnings):
    text = group.find('{*}text')
    old = original.find('{*}text')
    def layout_key(line):
        parent = svg_attributes(line)
        keys = ('x','y','font-size','font-family','font-weight','font-style','font-variation-settings',
                'font-feature-settings','font-kerning','font-variant-ligatures','word-spacing','letter-spacing','fill')
        return [(span.text, tuple(style.get(k) for k in keys)) for span in line for style in [svg_attributes(span,parent)]]
    if layout_key(old) == layout_key(text): return
    templates = [band for band in group if band.get('data-decoration-span') is not None]
    positions = {}
    pen, baseline = float(text.get('x')), float(text.get('y'))
    for span in text:
        index = span.get('data-decoration-run')
        if index is None: continue
        pen = float(span.get('x', pen))
        baseline = float(span.get('y', baseline))
        width = text_advance(span, svg_attributes(text), fonts)
        if width is None:
            warnings.append('无法测量修订文字的字体，已保留原装饰线，请检查线长。')
            return
        positions.setdefault(index, []).append((span, pen, baseline, width))
        pen += width
    for band in templates:
        index = band.get('data-decoration-span')
        orig_span = old.find(f'{{*}}tspan[@data-decoration-run="{index}"]')
        if orig_span is None: continue
        height = float(band.get('height'))
        center = float(band.get('y')) + height/2 - float(orig_span.get('y', old.get('y')))
        position = list(group).index(band)
        group.remove(band)
        for span, x, y, width in positions.get(index, []):
            if width <= 0: continue
            replacement = copy.deepcopy(band)
            ratio = float(span.get('font-size'))/float(orig_span.get('font-size'))
            thickness = height*ratio if band.get('data-font-thickness')=='true' else height
            offset = center*ratio if band.get('data-font-offset')=='true' else center
            for key, value in [('x',x), ('y',y+offset-thickness/2), ('width',width), ('height',thickness)]:
                replacement.set(key, format(value, '.12g'))
            if band.get('data-follow-fill') == 'true':
                replacement.set('fill', svg_attributes(span, svg_attributes(text)).get('fill', band.get('fill')))
            group.insert(position, replacement)
            position += 1


def replace_text_slots(block, values):
    # 大小写以整个逻辑块判断词首和词尾，片段边界可出现在一个单词内部。
    current = set(block.iter())
    parts = [(node, field, values[node,field]) for node,field in text_slots(block)]
    if not parts: return
    parents = {child:parent for parent in current for child in parent}
    full = ''.join(value for _,_,value in parts)
    lower = full.lower()
    pos = lower_pos = 0
    edited = any(getattr(node,field) != value for node,field,value in parts)
    if not edited: return
    for node, field, value in parts:
        style = node.get('data-text-transform') or parents.get(node, block).get('data-text-transform')
        if style == 'uppercase': shown = value.upper()
        elif style == 'lowercase': shown = lower[lower_pos:lower_pos+len(value.lower())]
        elif style == 'capitalize':
            shown = ''.join(c.upper() if pos+i==0 or full[pos+i-1].isspace() else c for i,c in enumerate(value))
        else: shown = value
        setattr(node, field, shown)
        pos += len(value)
        lower_pos += len(value.lower())


def edit_svg(root, item, flow_lines=(), warnings=None, fonts=None):
    warnings = warnings if warnings is not None else []
    overrides = part_styles(root, item.get('parts'))
    decorated = [g for g in root.iter() if g.get('data-decorated-line') == 'true'] if item else []
    original_groups = [copy.deepcopy(g) for g in decorated]
    before = copy.deepcopy(root) if flow_lines else None
    widths = measurement_fonts(root, fonts) if flow_lines or decorated else {}
    blocks = text_blocks(root) if 'text' in item else []
    local = {}
    for key, override in item.get('blocks', {}).items():
        if int(key) >= len(blocks):
            raise ValueError('未知文本块')
        for node in blocks[int(key)].iter():
            local[node] = override.get('style', {})
    if 'text' in item:
        slots = list(text_slots(root))
        if len(slots) != len(item['text']):
            raise ValueError('SVG text runs changed since draft creation')
        values = dict(zip(slots, item['text']))
        for block in blocks:
            replace_text_slots(block, values)
    names = {'fontFamily': 'font-family', 'fontSize': 'font-size', 'fontWeight': 'font-weight',
             'fill': 'fill', 'stroke': 'stroke', 'strokeWidth': 'stroke-width'}
    paint_ids = {node.get('id') for node in root.iter() if node.tag.split('}')[-1] in ('pattern','linearGradient','radialGradient')}
    definition_nodes = {n for defs in root.findall('.//{*}defs') for n in defs.iter()}
    definition_nodes.update(n for g in root.iter() if g.get('data-content-readonly') == 'true' for n in g.iter())
    for element in root.iter():
        if element in definition_nodes or element.get('data-decoration-span') is not None: continue
        if element.tag.split('}')[-1] not in ('text', 'tspan', 'path', 'rect', 'circle', 'ellipse', 'line', 'polygon', 'polyline'):
            continue
        style = {p.split(':', 1)[0].strip(): p.split(':', 1)[1].strip() for p in element.get('style', '').split(';') if ':' in p}
        settings = {**item.get('style', {}), **overrides.get(element, {}), **local.get(element, {})}
        for name, value in settings.items():
            if element.get('data-emoji') == 'true' and name in ('fontFamily', 'fontWeight'):
                continue
            if name=='fill' and str(value).startswith('url(') and value[5:-1] not in paint_ids:
                raise ValueError('未知的本图层材质')
            element.set(names[name], str(value)); style[names[name]] = str(value)
        if 'fontWeight' in settings and element.get('data-emoji') != 'true':
            axes = style.get('font-variation-settings', element.get('font-variation-settings', ''))
            if re.search(r'["\']wght["\']', axes):
                style['font-variation-settings'] = re.sub(r'(["\']wght["\']\s*)[-+\d.eE]+',
                    lambda match: match[1]+str(settings['fontWeight']), axes)
                if 'font-variation-settings' in element.attrib:
                    element.set('font-variation-settings', style['font-variation-settings'])
        if settings.get('strokeWidth') == 0:
            element.set('stroke', 'none'); style['stroke'] = 'none'
        if style:
            element.set('style', ';'.join(k+':'+v for k, v in style.items()))
    if before is not None and ('text' in item or set(item.get('style', {})) & {'fontFamily', 'fontSize', 'fontWeight'}):
        reflow_text(before, root, flow_lines, warnings, widths)
    apply_effects(root, item.get('effects', {}), warnings, fonts)
    for key, override in item.get('blocks', {}).items():
        apply_effects(root, override.get('effects', {}), warnings, fonts, scope=blocks[int(key)])
    if any('text' in override for override in item.get('blocks', {}).values()):
        for slot, (node, field) in enumerate(text_slots(root)):
            if field == 'text':
                node.set('data-editor-slot', str(slot))
    for index, block in enumerate(blocks):
        override = item.get('blocks', {}).get(str(index), {})
        if 'text' in override:
            if not vertical_block(block):
                raise ValueError('整块文字编辑仅适用于已声明的多列竖排')
            edit_vertical_block(block, override['text'])
            root.set('overflow', 'visible')
        if upright_column(block):
            reflow_column(block)
    if 'text' in item and any('\n' in value or '\r' in value for value in item['text']):
        position_line_breaks(root, slots)
    for original, group in zip(original_groups, decorated):
        update_decoration_bands(original, group, widths, warnings)
    return root


def read_drafts(run):
    file = Path(run) / 'editor-layout.json'
    if not file.exists():
        return {'version': 1, 'samples': []}
    value = json.loads(file.read_text())
    if value.get('version') != 1 or not isinstance(value.get('samples'), list):
        raise ValueError('Invalid editor draft file')
    return value


def apply_drafts(run, scenes, drafts):
    scenes = copy.deepcopy(scenes)
    saved = {(sample['dataset'], sample['id']): sample['state'] for sample in drafts['samples']}
    for scene in scenes:
        state = saved.get((scene['dataset'], scene['sample_id']))
        if state is None:
            continue
        revised = effective_scene(run, scene, state)
        scene.clear(); scene.update(revised)
        state = validate_state(state, initial_state(run, scene), scene)
        scene['canvas'] = {'width': state['canvasWidth'], 'height': state['canvasHeight']}
        edits = {item['id']: item for item in state['items']}
        for layer in scene['layers']:
            item = edits[layer['boxId']]
            layer['placement'] = {'x': item['x'], 'y': item['y']}
            layer['z_index'] = item['z']; layer['editor'] = item
            if layer.get('editableKind') == 'content' and 'text' in item:
                root = edit_svg(svg_root(run, layer), item, fonts=layer_fonts(run, layer, scene=scene))
                for index, line in enumerate(layer['textContent']['lines']):
                    if not line.get('native_markup'):
                        continue
                    group = next(g for g in root.iter() if g.get('data-content-index') == str(index))
                    line['native_markup'] = ET.tostring(group, encoding='unicode')
                    vertical = next((b for b in text_blocks(group) if vertical_block(b)), None)
                    shown = block_text(vertical) if vertical is not None else ''.join(getattr(n, field) or '' for n, field in text_slots(group))
                    if shown != line['text']:
                        line['text'] = shown
                        line['source_revision'] = hashlib.sha256(shown.encode()).hexdigest()
                        line['source_map'] = []
                        line['source_map_status'] = 'edited_native_text'

    return scenes
