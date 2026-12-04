"""基础矢量资产：结构验证、限定属性修正与场景引用隔离。"""
import argparse
import hashlib
import json
import math
import re
from pathlib import Path
import xml.etree.ElementTree as ET

from fontTools.svgLib.path import parse_path
from fontTools.pens.recordingPen import RecordingPen

NS = 'http://www.w3.org/2000/svg'
ET.register_namespace('', NS)
TAGS = set('svg g defs path rect circle ellipse line polyline polygon linearGradient radialGradient stop clipPath filter feDropShadow title desc'.split())
DRAW = set('path rect circle ellipse line polyline polygon'.split())
ATTRS = set('id data-part width height viewBox overflow x y x1 y1 x2 y2 cx cy r rx ry d points fill stroke stroke-width stroke-linecap stroke-linejoin stroke-miterlimit stroke-dasharray stroke-dashoffset opacity fill-opacity stroke-opacity fill-rule clip-rule transform clip-path gradientUnits gradientTransform spreadMethod offset stop-color stop-opacity fx fy fr clipPathUnits'.split())
NUM = r'[-+]?(?:\d*\.\d+|\d+\.?\d*)(?:[eE][-+]?\d+)?'
REFERENCE_ATTRS = {'fill', 'stroke', 'clip-path', 'filter'}
FILTER_ATTRS = set('filterUnits primitiveUnits color-interpolation-filters'.split())
SHADOW_ATTRS = set('dx dy stdDeviation flood-color flood-opacity in'.split())
FILTER_PRIMITIVES = set('feDropShadow feMorphology feGaussianBlur feComposite feOffset feFlood feMerge feMergeNode'.split())
PRIMITIVE_ATTRS = SHADOW_ATTRS | {'in2', 'operator', 'radius', 'result'}
TAGS |= FILTER_PRIMITIVES
ATTRS |= FILTER_ATTRS | PRIMITIVE_ATTRS | {'filter', 'paint-order'}
LOCAL_URL = re.compile(r'''url\(\s*(['"]?)#([\w.-]+)\1\s*\)''', re.I)
NUMERIC_ATTRS = set('width height viewBox x y x1 y1 x2 y2 cx cy r rx ry d points stroke-width stroke-miterlimit stroke-dasharray stroke-dashoffset opacity fill-opacity stroke-opacity transform gradientTransform offset stop-opacity fx fy fr'.split())
LENGTH = rf'{NUM}(?:%|px|em|ex|in|cm|mm|pt|pc)?'
SEPARATOR = r'(?:\s+,?\s*|,\s*)'
LENGTH_ATTRS = set('width height x y x1 y1 x2 y2 cx cy r rx ry stroke-width stroke-dashoffset fx fy fr'.split())
NONNEGATIVE_ATTRS = set('width height r rx ry stroke-width fr stroke-dasharray'.split())
TRANSFORM_ARITY = {'matrix': {6}, 'translate': {1, 2}, 'scale': {1, 2}, 'rotate': {1, 3}, 'skewX': {1}, 'skewY': {1}}


def local(tag):
    return tag.rsplit('}', 1)[-1]


def numbers(value):
    return [float(v) for v in re.findall(NUM, value)]


def numeric_list(value, token=NUM):
    return re.fullmatch(rf'\s*{token}(?:{SEPARATOR}{token})*\s*', value) is not None


def filter_number(node, key, low, high, default=None):
    value = node.get(key, default)
    if value is None or not re.fullmatch(NUM, value) or not low <= float(value) <= high:
        raise ValueError(f'Invalid filter parameter: {key}')
    return float(value)


def filter_frame(element):
    allowed = FILTER_ATTRS | {'id', 'x', 'y', 'width', 'height'}
    if local(element.tag) != 'filter' or set(element.attrib) - allowed:
        raise ValueError('Expected a bounded shadow filter')
    if any(element.get(k) != v for k, v in [('filterUnits', 'userSpaceOnUse'),
            ('primitiveUnits', 'userSpaceOnUse'), ('color-interpolation-filters', 'sRGB')]):
        raise ValueError('Shadow filters require userSpaceOnUse units and sRGB')
    frame = [filter_number(element, k, -16384 if k in {'x', 'y'} else 0, 16384) for k in ('x', 'y', 'width', 'height')]
    if min(frame[2:]) <= 0 or frame[2] * frame[3] > 32000000:
        raise ValueError('Shadow filter region exceeds pixel budget or is empty')
    return frame


def shadow_filter(element):
    """统一限定 SVG 阴影语义，导出器也按同一契约判定可转换范围。"""
    frame = filter_frame(element)
    children = list(element)
    if len(children) != 1 or local(children[0].tag) != 'feDropShadow':
        raise ValueError('A filter must contain exactly one feDropShadow')
    shadow = children[0]
    if list(shadow) or set(shadow.attrib) - SHADOW_ATTRS - {'id'} or shadow.get('in', 'SourceGraphic') != 'SourceGraphic':
        raise ValueError('feDropShadow must consume SourceGraphic with no filter chain')
    color = shadow.get('flood-color', '')
    if not re.fullmatch(r'#[0-9a-fA-F]{6}', color):
        raise ValueError('Shadow flood-color must be #RRGGBB')
    return {'frame': frame, 'dx': filter_number(shadow, 'dx', -8192, 8192),
            'dy': filter_number(shadow, 'dy', -8192, 8192), 'sigma': filter_number(shadow, 'stdDeviation', 0, 256),
            'color': color, 'opacity': filter_number(shadow, 'flood-opacity', 0, 1, '1')}


def graphic_filter(element):
    """只接受三种完整模板；result 是滤镜内部的依赖名，不是全局资源 ID。"""
    children = list(element)
    if len(children) == 1 and local(children[0].tag) == 'feDropShadow':
        return {'kind': 'shadow', **shadow_filter(element)}
    frame = filter_frame(element)
    names = set()

    def primitive(n, tag, inputs, numeric=(), color=False, result=True):
        allowed = {'id'} | set(inputs) | {k for k, _, _, _ in numeric}
        if color: allowed.add('flood-color')
        if result: allowed.add('result')
        if local(n.tag) != tag or list(n) or set(n.attrib) - allowed or any(n.get(k) != v for k, v in inputs.items()):
            raise ValueError('Unsupported filter primitive or dependency: '+tag)
        values = {}
        for key, low, high, default in numeric:
            values[key] = filter_number(n, key, low, high, default)
        if color:
            values['color'] = n.get('flood-color', '')
            if not re.fullmatch(r'#[0-9a-fA-F]{6}', values['color']):
                raise ValueError('Filter flood-color must be #RRGGBB')
        name = n.get('result')
        if result:
            if not name or not re.fullmatch(r'[A-Za-z_][\w.-]*', name) or name in names | {'SourceGraphic', 'SourceAlpha', 'BackgroundImage', 'BackgroundAlpha', 'FillPaint', 'StrokePaint'}:
                raise ValueError('Filter result must be unique and not reserved')
            names.add(name)
        return name, values

    if len(children) == 3:
        name, radius = primitive(children[0], 'feMorphology', {'in': 'SourceAlpha', 'operator': 'erode'}, [('radius', 0, 256, None)])
        name, blur = primitive(children[1], 'feGaussianBlur', {'in': name}, [('stdDeviation', 0, 256, None)])
        primitive(children[2], 'feComposite', {'in': 'SourceGraphic', 'in2': name, 'operator': 'in'}, result=False)
        return {'kind': 'soft-edge', 'frame': frame, 'radius': radius['radius'], 'sigma': blur['stdDeviation'], 'dx': 0, 'dy': 0}
    if len(children) != 9:
        raise ValueError('Expected a single shadow, soft-edge chain or two independent light branches')
    branches = []
    for start in (0, 4):
        name, blur = primitive(children[start], 'feGaussianBlur', {'in': 'SourceAlpha'}, [('stdDeviation', 0, 256, None)])
        name, offset = primitive(children[start+1], 'feOffset', {'in': name}, [('dx', -8192, 8192, None), ('dy', -8192, 8192, None)])
        flood, paint = primitive(children[start+2], 'feFlood', {}, [('flood-opacity', 0, 1, '1')], color=True)
        result, _ = primitive(children[start+3], 'feComposite', {'in': flood, 'in2': name, 'operator': 'in'})
        branches.append({'result': result, 'sigma': blur['stdDeviation'], **offset,
                         'color': paint['color'], 'opacity': paint['flood-opacity']})
    merge = children[-1]
    if local(merge.tag) != 'feMerge' or set(merge.attrib) - {'id'} or len(merge) != 3:
        raise ValueError('Light branches must merge once, followed by SourceGraphic')
    for child, expected in zip(merge, [b['result'] for b in branches]+['SourceGraphic']):
        primitive(child, 'feMergeNode', {'in': expected}, result=False)
    return {'kind': 'lights', 'frame': frame, 'branches': branches}


def filter_padding(effect):
    branches = effect.get('branches', [effect])
    return max(4*b['sigma']+max(abs(b['dx']), abs(b['dy'])) for b in branches)


def validate_filters(root):
    nodes = list(root.iter())
    resources = {n.get('id'): n for n in nodes if n.get('id')}
    parents = {child: parent for parent in nodes for child in parent}
    for n in nodes:
        tag = local(n.tag)
        if tag == 'filter':
            if local(parents[n].tag) != 'defs':
                raise ValueError('Shadow filters must be inside defs')
            graphic_filter(n)
        elif tag in FILTER_PRIMITIVES:
            expected = 'feMerge' if tag == 'feMergeNode' else 'filter'
            if local(parents[n].tag) != expected:
                raise ValueError(tag+' must be inside '+expected)
        elif (FILTER_ATTRS | PRIMITIVE_ATTRS) & n.attrib.keys():
            raise ValueError('Filter parameters may only appear on filter definitions')
        for key in REFERENCE_ATTRS & n.attrib.keys():
            match = LOCAL_URL.fullmatch(n.get(key).strip())
            if key == 'filter':
                if tag not in DRAW | {'g'} or (not match and n.get(key) != 'none'):
                    raise ValueError('Only shapes/groups may reference a shadow filter')
                if match and local(resources[match[2]].tag) != 'filter':
                    raise ValueError('filter must reference a filter definition')
            elif match and local(resources[match[2]].tag) in {'filter'} | FILTER_PRIMITIVES:
                raise ValueError('Shadow resources cannot be used as paint or clip')


def validate_numeric(key, value, context):
    values = numbers(value)
    if re.search(r'(?i)(?:\bnan\b|\binf(?:inity)?\b)', value) or any(not math.isfinite(v) or abs(v) > 1e8 for v in values):
        raise ValueError(f'Nonfinite or excessive numeric value: {context}')
    text = value.strip()
    # 路径沿用专用解析器；其余属性检查完整语法，不能只抽取其中的数字。
    if key == 'd':
        return
    if key in {'transform', 'gradientTransform'}:
        calls = list(re.finditer(r'([A-Za-z]+)\s*\(([^()]*)\)', text))
        valid = bool(calls)
        end = 0
        for call in calls:
            gap = text[end:call.start()]
            valid = valid and bool(re.fullmatch(r'\s*' if end == 0 else r'\s*,?\s*', gap))
            valid = valid and numeric_list(call[2]) and len(numbers(call[2])) in TRANSFORM_ARITY.get(call[1], set())
            end = call.end()
        valid = valid and not text[end:].strip()
        valid = valid or not text or text == 'none'
    elif key in {'points', 'viewBox'}:
        valid = numeric_list(text) and (len(values) == 4 if key == 'viewBox' else len(values) % 2 == 0)
        valid = valid or (key == 'points' and not text)
    elif key == 'stroke-dasharray':
        valid = text in {'none', 'inherit'} or numeric_list(text, LENGTH)
    else:
        token = LENGTH if key in LENGTH_ATTRS else rf'{NUM}%?' if key != 'stroke-miterlimit' else NUM
        valid = re.fullmatch(token, text) is not None
        if key in {'opacity', 'fill-opacity', 'stroke-opacity', 'stop-opacity', 'stroke-width', 'stroke-dashoffset', 'stroke-miterlimit'}:
            valid = valid or text == 'inherit'
        if key in {'width', 'height', 'rx', 'ry'}:
            valid = valid or text == 'auto'
    if not valid:
        raise ValueError(f'Invalid numeric attribute syntax: {context}')
    if (key in NONNEGATIVE_ATTRS and any(v < 0 for v in values)) or (key == 'stroke-miterlimit' and any(v < 1 for v in values)):
        raise ValueError(f'Numeric attribute out of range: {context}')


def validate(source, width, height, *, extra_tags=frozenset(), extra_attrs=frozenset()):
    if len(source.encode()) > 512 * 1024:
        raise ValueError('SVG exceeds 512 KiB limit')
    if re.search(r'<!DOCTYPE|<!ENTITY|<\?', source, re.I):
        raise ValueError('XML declarations, DTD and processing instructions are not accepted')
    root = ET.fromstring(source)
    if root.tag != '{' + NS + '}svg':
        raise ValueError('Expected SVG namespace and svg root')
    view_box = root.get('viewBox', '')
    if not re.fullmatch(rf'\s*{NUM}(?:(?:\s+,?\s*|,\s*){NUM}){{3}}\s*', view_box) or numbers(view_box) != [0, 0, width, height]:
        raise ValueError(f'viewBox must be 0 0 {width} {height}')
    for key, expected in [('width', width), ('height', height), ('x', 0), ('y', 0)]:
        value = root.get(key, '0' if key in {'x', 'y'} else '')
        match = re.fullmatch(rf'\s*({NUM})(?:px)?\s*', value)
        if not match or float(match[1]) != expected:
            raise ValueError(f'Root {key}={value!r} must be {expected} in native pixels')
        if key in root.attrib:
            root.set(key, str(expected))
    root.set('overflow', 'hidden')
    nodes = list(root.iter())
    if len(nodes) > 2048:
        raise ValueError('Too many SVG nodes')
    ids, refs, index, features = set(), [], [], set()
    tile_images = set()
    for defs in root.iter('{'+NS+'}defs'):
        for pattern in defs.findall('{'+NS+'}pattern'):
            children = list(pattern)
            if (len(children)!=1 or local(children[0].tag)!='image' or pattern.get('patternUnits')!='userSpaceOnUse'
                    or set(pattern.attrib) - {'id','width','height','patternUnits','patternTransform','data-material'}):
                raise ValueError('Expected a bounded material pattern')
            image=children[0]
            if (not re.fullmatch(r'textures/[0-9a-f]{64}\.png', image.get('href',''))
                    or len(image) or set(image.attrib) - {'id','width','height','href'}
                    or any(not re.fullmatch(r'[1-9][0-9]{0,3}',pattern.get(k,'')) or
                           int(pattern.get(k))>2048 or pattern.get(k)!=image.get(k) for k in ('width','height'))):
                raise ValueError('Invalid material tile')
            if int(pattern.get('width'))*int(pattern.get('height'))>524288:
                raise ValueError('Material area too large')
            tile_images.update((image,pattern))
    counter = 0

    def visit(node, depth=0, definition=False):
        nonlocal counter
        tag = local(node.tag)
        if node.tag != '{' + NS + '}' + tag or (tag not in TAGS | extra_tags and node not in tile_images) or (tag == 'svg' and depth):
            raise ValueError(f'Unsupported element: {tag}')
        if depth > 32:
            raise ValueError('SVG nesting exceeds 32')
        features.add(tag)
        definition = definition or tag in {'defs', 'clipPath', 'linearGradient', 'radialGradient', 'filter'}
        if node.tail and node.tail.strip():
            raise ValueError('Unexpected text between elements')
        if node.text and node.text.strip() and tag not in {'title', 'desc'}:
            raise ValueError('Visible text is outside this graphics-only route')
        for key, value in node.attrib.items():
            if node in tile_images and key in ('href','patternUnits','data-material'):
                continue
            if node in tile_images and key == 'patternTransform':
                key = 'gradientTransform'
            if key not in ATTRS | extra_attrs:
                raise ValueError(f'Unsupported attribute: {key}')
            # 名称和部件说明是元数据，不按资源引用或坐标解析。
            if key in {'id', 'data-part'}:
                continue
            context = f'{tag}#{node.get("id", "(no-id)")} {key}={value!r}'
            if key == 'paint-order':
                order = value.split()
                if value not in {'normal', 'inherit'} and (not order or len(order) != len(set(order)) or set(order) - {'fill', 'stroke', 'markers'}):
                    raise ValueError(f'Invalid paint-order: {context}')
            if re.search(r'(?i)(?:https?:|file:|data:|javascript:|@import)', value):
                raise ValueError(f'External resources are not accepted: {context}')
            if re.search(r'\burl\s*\(', value, re.I):
                match = LOCAL_URL.fullmatch(value.strip())
                if not match or key not in REFERENCE_ATTRS:
                    raise ValueError(f'Only local url(#id) references in fill/stroke/clip-path/filter are accepted: {context}')
                refs.append(match[2])
                node.set(key, f'url(#{match[2]})')
            if key in NUMERIC_ATTRS:
                validate_numeric(key, value, context)
        if tag == 'path':
            data = node.get('d', '')
            if re.sub(NUM + r'|[MmZzLlHhVvCcSsQqTtAa\s,]', '', data):
                raise ValueError('Unsupported path token')
            pen = RecordingPen()
            parse_path(data, pen)
            counter += len(pen.value)
            if not pen.value:
                raise ValueError('Empty path')
        if node.get('id'):
            if not re.fullmatch(r'[A-Za-z_][\w.-]*', node.get('id')) or node.get('id') in ids:
                raise ValueError('Invalid or duplicate node ID')
            ids.add(node.get('id'))
        if tag in DRAW and not definition:
            index.append({'element_index': nodes.index(node), 'tag': tag, 'id': node.get('id'), 'part': node.get('data-part'),
                          'fill': node.get('fill'), 'stroke': node.get('stroke')})
        for child in node:
            visit(child, depth + 1, definition)

    visit(root)
    if counter > 20000 or not index:
        raise ValueError('Excessive path segments or no drawable elements')
    if set(refs) - ids:
        raise ValueError('Unresolved local references: ' + ','.join(sorted(set(refs) - ids)))
    validate_filters(root)
    # 补充确定性 ID，不改变部件几何；保留模型原始版本供审查。
    for i, node in enumerate(nodes):
        if not node.get('id'):
            candidate = f'node-{i}'
            while candidate in ids:
                candidate += '-auto'
            node.set('id', candidate)
            ids.add(candidate)
    for item in index:
        item['id'] = nodes[item['element_index']].get('id')
    graph = {node.get('id'): [child.get('id') for child in node] + [ref for key, value in node.attrib.items() if key in REFERENCE_ATTRS for ref in re.findall(r'url\(#([\w.-]+)\)', value)] for node in nodes}
    visiting, done = set(), set()

    def check_cycle(identifier):
        if identifier in visiting:
            raise ValueError('Cyclic SVG resource reference')
        if identifier in done:
            return
        visiting.add(identifier)
        for target in graph[identifier]:
            check_cycle(target)
        visiting.remove(identifier)
        done.add(identifier)

    check_cycle(root.get('id'))
    definition_nodes = {id(n) for parent in nodes if local(parent.tag) in {'defs', 'clipPath', 'linearGradient', 'radialGradient'} for n in parent.iter()}
    normalized = ET.tostring(root, encoding='unicode')
    return root, {'version': 1, 'features': sorted(features), 'nodes': len(nodes), 'path_segments': counter, 'drawables': index, 'parts': [{'id': n.get('id'), 'tag': local(n.tag), 'part': n.get('data-part')} for n in nodes if local(n.tag) in DRAW | {'g'} and id(n) not in definition_nodes],
                  'resourceIds': [n.get('id') for n in nodes if local(n.tag) in {'pattern','linearGradient', 'radialGradient', 'stop', 'filter'} | FILTER_PRIMITIVES],
                  'sha256': hashlib.sha256(normalized.encode()).hexdigest()}


def repair_local(source, width, height):
    """只修复无需推断图形意图的格式错误，再交给原校验器完整检查。"""
    if len(source.encode()) > 512 * 1024 or re.search(r'<!DOCTYPE|<!ENTITY', source, re.I):
        raise ValueError('Local repair cannot change oversized SVG or XML declarations with entities')
    changes = []
    text = source.lstrip('\ufeff').strip()
    declaration = re.match(r'<\?xml\s+version=[\'"]1\.0[\'"](?:\s+encoding=[\'"]UTF-8[\'"])?\s*\?>', text, re.I)
    if declaration:
        text = text[declaration.end():].lstrip()
        changes.append({'kind': 'xml_declaration'})
    if re.search(r'<\?', text):
        raise ValueError('Local repair cannot change processing instructions')
    root = ET.fromstring(text)
    nodes = list(root.iter())
    if root.tag == 'svg' and all(n.tag in TAGS for n in nodes):
        for node in nodes:
            node.tag = '{' + NS + '}' + node.tag
        changes.append({'kind': 'svg_namespace'})
    if root.tag != '{' + NS + '}svg':
        raise ValueError('Local repair cannot change foreign or mixed namespaces')
    # 仅补缺失的画布字段；已有字段不一致时不能自行缩放或改框。
    view_box = root.get('viewBox', '')
    frame_matches = numeric_list(view_box) and numbers(view_box) == [0, 0, width, height]
    for key, expected in [('width', width), ('height', height)]:
        if key not in root.attrib and frame_matches:
            root.set(key, str(expected))
            changes.append({'kind': 'missing_frame_attribute', 'attribute': key})
    if 'viewBox' not in root.attrib and all(
            re.fullmatch(rf'\s*{NUM}(?:px)?\s*', root.get(key, ''))
            and numbers(root.get(key))[0] == value for key, value in [('width', width), ('height', height)]):
        root.set('viewBox', f'0 0 {width} {height}')
        changes.append({'kind': 'missing_frame_attribute', 'attribute': 'viewBox'})
    refs = set()
    for node in nodes:
        for key, value in list(node.attrib.items()):
            if key in NUMERIC_ATTRS and '\u2212' in value:
                node.set(key, value.replace('\u2212', '-'))
                changes.append({'kind': 'numeric_minus', 'id': node.get('id'), 'attribute': key})
            if re.search(r'\burl\s*\(', value, re.I):
                if key in {'id', 'data-part'}:
                    continue
                match = LOCAL_URL.fullmatch(value.strip())
                if not match or key not in REFERENCE_ATTRS:
                    raise ValueError('Local repair cannot infer an invalid resource reference')
                refs.add(match[2])
    counts = {}
    for node in nodes:
        if node.get('id'):
            counts[node.get('id')] = counts.get(node.get('id'), 0) + 1
    if any(counts.get(ref, 0) > 1 for ref in refs):
        raise ValueError('Local repair cannot disambiguate a referenced duplicate ID')
    reserved, seen, renamed = set(counts), set(), {}
    for index, node in enumerate(nodes):
        old = node.get('id')
        if not old:
            continue
        if not re.fullmatch(r'[A-Za-z_][\w.-]*', old) or old in seen:
            new = f'local-node-{index}'
            while new in reserved:
                new += '-auto'
            reserved.add(new)
            node.set('id', new)
            if old in refs:
                renamed[old] = new
            changes.append({'kind': 'node_id', 'from': old, 'to': new})
        seen.add(old)
    for node in nodes:
        for key in REFERENCE_ATTRS & node.attrib.keys():
            match = LOCAL_URL.fullmatch(node.get(key).strip())
            if match and match[2] in renamed:
                node.set(key, f'url(#{renamed[match[2]]})')
    if not changes:
        raise ValueError('No deterministic local repair applies')
    root, report = validate(ET.tostring(root, encoding='unicode'), width, height)
    report['localRepairChanges'] = changes
    return root, report


PAINT = set('fill stroke fill-opacity stroke-opacity opacity stop-color stop-opacity'.split())
GEOMETRY = set('d points x y x1 y1 x2 y2 cx cy r rx ry transform stroke-width'.split())
GRADIENT = set('x1 y1 x2 y2 cx cy r fx fy fr offset gradientUnits gradientTransform spreadMethod'.split())


def patch_structure(root, value, request, width, height, report):
    targets, region, operation = request.get('target_ids'), request.get('region'), request.get('operation')
    if not isinstance(targets, list) or len(targets) != 1 or targets[0] not in {p['id'] for p in report['parts']}:
        raise ValueError('Structure repair requires one visible non-root part')
    if (not isinstance(region, list) or len(region) != 4 or any(type(n) is not int for n in region)
            or min(region[:2]) < 0 or min(region[2:]) <= 0
            or region[0] + region[2] > width or region[1] + region[3] > height):
        raise ValueError('Structure region must be native pixel xywh within the layer')
    if operation not in {'replace', 'append', 'insert_after'}:
        raise ValueError('Unsupported structure operation')
    if (not isinstance(value, dict) or set(value) != {'operation', 'target_id', 'svg'}
            or value['operation'] != operation or value['target_id'] != targets[0] or not isinstance(value['svg'], str)):
        raise ValueError('Structure response differs from the requested operation/target')
    fragment = value['svg']
    if len(fragment.encode()) > 64 * 1024 or re.search(r'<!|<\?', fragment):
        raise ValueError('Invalid or oversized structure fragment')
    wrapper = ET.fromstring(f'<svg xmlns="{NS}">{fragment}</svg>')
    if len(wrapper) != 1 or (wrapper.text or '').strip() or (wrapper[0].tail or '').strip():
        raise ValueError('Expected exactly one structure fragment')
    replacement = wrapper[0]
    if local(replacement.tag) not in DRAW | {'g'} or len(list(replacement.iter())) > 256:
        raise ValueError('Structure fragment must be a visible shape/group with at most 256 nodes')
    if any(not node.get('id') for node in replacement.iter() if local(node.tag) not in {'title', 'desc'}):
        raise ValueError('Structure fragment nodes require stable IDs')
    target = next(n for n in root.iter() if n.get('id') == targets[0])
    parent = next(n for n in root.iter() if target in list(n))
    if operation == 'replace':
        removed_ids = {n.get('id') for n in target.iter()}
        # 共享资源及被其它部件引用的节点不能被局部结构修正间接改写。
        for node in root.iter():
            if node.get('id') not in removed_ids and any(ref in removed_ids for key, val in node.attrib.items()
                    if key in REFERENCE_ATTRS for ref in re.findall(r'url\(#([\w.-]+)\)', val)):
                raise ValueError('Structure target is referenced outside the selected part')
        protected = set(target.attrib) - (GEOMETRY | {'width', 'height'})
        protected |= {'id', 'transform', 'clip-path', 'opacity'}
        if local(target.tag) == 'g':
            if local(replacement.tag) != 'g' or replacement.attrib != target.attrib:
                raise ValueError('Replacing a group must preserve its wrapper attributes')
        elif any(replacement.get(key) != target.get(key) for key in protected):
            raise ValueError('Replacing a shape must preserve its ID, paint and coordinate context')
        parent[list(parent).index(target)] = replacement
    elif operation == 'append':
        if local(target.tag) != 'g':
            raise ValueError('Append requires an existing visible group')
        target.append(replacement)
    else:
        parent.insert(list(parent).index(target) + 1, replacement)
    return validate(ET.tostring(root, encoding='unicode'), width, height)


def patch(source, value, request, width, height):
    root, report = validate(source, width, height)
    if request.get('scope') == 'structure':
        return patch_structure(root, value, request, width, height, report)
    nodes = {n.get('id'): n for n in root.iter()}
    targets = request.get('target_ids')
    scope = request.get('scope')
    if scope not in {'paint', 'geometry', 'material'} or not isinstance(targets, list) or not targets:
        raise ValueError('Expected scope paint/geometry/material and nonempty target_ids')
    if any(i not in nodes or nodes[i] is root for i in targets):
        raise ValueError('Repair targets must be existing non-root IDs')
    allowed_ids = {n.get('id') for i in targets for n in nodes[i].iter()}
    if not isinstance(value, dict) or set(value) - {'edits', 'definitions', 'patterns'} or not isinstance(value.get('edits'), list):
        raise ValueError('Expected edits array and optional definitions/patterns')
    if 'patterns' in value:
        patterns=value['patterns']
        if scope!='material' or not isinstance(patterns,list) or any(not isinstance(item,dict)
            or item.get('target_id') not in allowed_ids or local(nodes[item['target_id']].tag) not in DRAW for item in patterns):
            raise ValueError('Patterns require material scope and selected drawable targets')
    for edit in value['edits']:
        if not isinstance(edit, dict) or set(edit) != {'id', 'attributes'} or edit['id'] not in allowed_ids:
            raise ValueError('Edit is outside requested target IDs')
        node = nodes[edit['id']]
        if local(node.tag) in {'filter'} | FILTER_PRIMITIVES:
            raise ValueError('Shadow definitions are immutable during repair; add a new filter and rebind selected parts')
        allowed = GEOMETRY if scope == 'geometry' else PAINT | (GRADIENT if scope == 'material' and local(node.tag) in {'linearGradient', 'radialGradient', 'stop'} else set())
        if scope == 'material' and local(node.tag) in DRAW | {'g'}:
            allowed |= {'filter', 'paint-order'}
        if scope == 'geometry' and local(node.tag) == 'rect':
            allowed = allowed | {'width', 'height'}
        if not isinstance(edit['attributes'], dict):
            raise ValueError('attributes must be an object')
        for key, value_ in edit['attributes'].items():
            if key not in allowed or not isinstance(value_, str):
                raise ValueError(f'{scope} cannot edit {key}; values must be strings')
            node.set(key, value_)
    definitions = value.get('definitions', '')
    if definitions:
        if scope != 'material' or not isinstance(definitions, str) or re.search(r'<!|<\?', definitions):
            raise ValueError('Only material repairs may add gradient or shadow definitions')
        wrapper = ET.fromstring(f'<svg xmlns="{NS}">{definitions}</svg>')
        if len(wrapper) != 1 or local(wrapper[0].tag) != 'defs':
            raise ValueError('definitions must contain a single defs')
        for n in wrapper[0].iter():
            if local(n.tag) not in {'defs', 'linearGradient', 'radialGradient', 'stop', 'filter'} | FILTER_PRIMITIVES:
                raise ValueError('Only gradients or bounded shadow filters may be added')
        root.insert(0, wrapper[0])
    return validate(ET.tostring(root, encoding='unicode'), width, height)


def diagnostic(source, width, height, expand_filters=False):
    root, _ = validate(source, width, height)
    # 嵌套视口保留百分比、渐变与裁剪的原坐标，仅观察根窗口之外的绘制。
    filters = [n for n in root.iter() if local(n.tag) == 'filter']
    effects = [graphic_filter(f) for f in filters]
    margin = max(16, min(64, math.ceil(max(width, height) * .25)),
                 max((math.ceil(filter_padding(f)) for f in effects), default=0))
    if (width + margin * 2) * (height + margin * 2) > 32000000:
        raise ValueError('Diagnostic viewport exceeds pixel budget')
    outer = ET.Element('{' + NS + '}svg', width=str(width + margin * 2), height=str(height + margin * 2))
    root.set('x', str(margin))
    root.set('y', str(margin))
    root.set('overflow', 'visible')
    if expand_filters:
        for f in filters:
            effect = graphic_filter(f)
            padding = max(margin, math.ceil(filter_padding(effect)))
            x, y, w, h = effect['frame']
            if (w+padding*2)*(h+padding*2) > 32000000:
                raise ValueError('Expanded filter diagnostic exceeds pixel budget')
            f.attrib.update(x=str(x-padding), y=str(y-padding), width=str(w+padding*2), height=str(h+padding*2))
    outer.append(root)
    return outer, {'margin': margin, 'width': width, 'height': height, 'filterCount': len(filters)}


def embed(source, width, height, prefix):
    root, _ = validate(source, width, height)
    if not re.fullmatch(r'[A-Za-z_][\w.-]*', prefix):
        raise ValueError('Invalid scene namespace')
    for n in root.iter():
        n.set('id', prefix + n.get('id'))
        for key, val in list(n.attrib.items()):
            if key in REFERENCE_ATTRS:
                n.set(key, re.sub(r'url\(#([\w.-]+)\)', lambda m: 'url(#' + prefix + m[1] + ')', val))
    return ET.tostring(root, encoding='unicode')



def bind_patterns(source, width, height, items):
    root, report = validate(source, width, height)
    allowed = {p['id'] for p in report['parts'] if p['tag'] in DRAW}
    nodes = {n.get('id'):n for n in root.iter()}
    defs = ET.Element('{'+NS+'}defs')
    root.insert(0,defs)
    known = {}
    for item in items:
        target = item['target_id']
        if target not in allowed:
            raise ValueError('Invalid or duplicate material target')
        allowed.remove(target)
        tile = item['pattern_asset']
        sha = tile['sha256']
        key = (sha, target)
        if key not in known:
            name = 'texture-'+sha+'-'+target
            while name in nodes:
                name += '-tile'
            known[key] = name
            size = {k:str(tile[k]) for k in ('width','height')}
            pattern = ET.SubElement(defs,'{'+NS+'}pattern',id=name,patternUnits='userSpaceOnUse',**size)
            if tile.get('texture'):
                from pptx_export import transform, multiply, IDENTITY
                parents = {child:parent for parent in root.iter() for child in parent}
                chain=[]; current=nodes[target]
                while current is not None:
                    chain.append(current); current=parents.get(current)
                total=IDENTITY
                for node in reversed(chain): total=multiply(total,transform(node.get('transform')))
                a,b,c,d,e,f=total; det=a*d-b*c
                if abs(det)<1e-10: raise ValueError('Singular material transform')
                inv=(d/det,-b/det,-c/det,a/det,(c*f-d*e)/det,(b*e-a*f)/det)
                m=tile['texture']['mapping']; ox,oy=tile.get('page_origin',[0,0])
                mapped=multiply(inv,(m['scale'][0],0,0,m['scale'][1],m['origin'][0]-ox,m['origin'][1]-oy))
                pattern.set('patternTransform','matrix('+ ' '.join(map(str,mapped))+')')
                pattern.set('data-material','masked-texture-v1')
            ET.SubElement(pattern,'{'+NS+'}image',href='textures/'+sha+'.png',**size)
        nodes[target].set('fill','url(#'+known[key]+')')
    return validate(ET.tostring(root,encoding='unicode'),width,height)

def resize_frame(source, width, height, target_w, target_h):
    root, _ = validate(source, width, height)
    if min(target_w, target_h) < 1:
        raise ValueError('Empty target SVG frame')
    # 在根的绘图内容外变换一次，保留路径、渐变、滤镜及所有可编辑部件的 ID。
    children = [child for child in root if local(child.tag) not in {'defs', 'title', 'desc'}]
    sx, sy = target_w / width, target_h / height
    wrapper = children[0] if len(children) == 1 else None
    if wrapper is not None and wrapper.get('data-part') == 'model-image-coordinate-frame' and local(wrapper.tag) == 'g' and re.fullmatch(r'scale\([0-9.eE+ -]+\)', wrapper.get('transform', '')):
        old_x, old_y = numbers(wrapper.get('transform'))
        wrapper.set('transform', f'scale({sx*old_x:.15g} {sy*old_y:.15g})')
    else:
        wrapper = ET.SubElement(root, '{'+NS+'}g', {'data-part':'model-image-coordinate-frame', 'transform':f'scale({sx:.15g} {sy:.15g})'})
        for child in children:
            root.remove(child)
            wrapper.append(child)
    root.set('viewBox', f'0 0 {target_w} {target_h}')
    root.set('width', str(target_w))
    root.set('height', str(target_h))
    return validate(ET.tostring(root, encoding='unicode'), target_w, target_h)


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('operation', choices=['resize-frame','bind-patterns','validate', 'repair-local', 'patch', 'embed', 'diagnostic', 'diagnostic-effects'])
    p.add_argument('source', type=Path)
    p.add_argument('width', type=int)
    p.add_argument('height', type=int)
    p.add_argument('--output', type=Path)
    p.add_argument('--response', type=Path)
    p.add_argument('--request', type=Path)
    p.add_argument('--prefix')
    a = p.parse_args()
    source = a.source.read_text()
    if a.operation == 'embed':
        print(embed(source, a.width, a.height, a.prefix))
    else:
        if a.operation == 'resize-frame':
            root, report = resize_frame(source, a.width, a.height, *map(int, a.prefix.split('x')))
        elif a.operation == 'bind-patterns':
            root,report = bind_patterns(source,a.width,a.height,json.loads(a.response.read_text()))
        elif a.operation == 'patch':
            root, report = patch(source, json.loads(a.response.read_text()), json.loads(a.request.read_text()), a.width, a.height)
        elif a.operation in {'diagnostic', 'diagnostic-effects'}:
            root, report = diagnostic(source, a.width, a.height, a.operation == 'diagnostic-effects')
        else:
            root, report = (repair_local if a.operation == 'repair-local' else validate)(source, a.width, a.height)
        a.output.write_text(ET.tostring(root, encoding='unicode'))
        print(json.dumps(report, ensure_ascii=False))
