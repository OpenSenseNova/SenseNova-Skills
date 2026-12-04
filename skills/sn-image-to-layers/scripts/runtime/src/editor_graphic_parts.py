"""按源SVG树定位图形部件，覆盖仅作用于可独立编辑的绘制节点。"""
import copy
import hashlib
import json
import math
import re
import xml.etree.ElementTree as ET

DRAW = {'path', 'rect', 'circle', 'ellipse', 'line', 'polygon', 'polyline'}
LABELS = {'path':'路径', 'rect':'矩形', 'circle':'圆', 'ellipse':'椭圆', 'line':'线',
          'polygon':'多边形', 'polyline':'折线', 'g':'分组'}
SKIP = {'defs', 'symbol', 'marker', 'clipPath', 'mask', 'pattern', 'style', 'metadata', 'title', 'desc'}


def tag(node):
    return node.tag.split('}')[-1]


def attrs(node, inherited=None):
    result = {**(inherited or {}), **node.attrib}
    result.update(p.split(':', 1) for p in node.get('style', '').split(';') if ':' in p)
    return {k.strip(): v.strip() for k, v in result.items()}


def graphic_index(root):
    references = {n.get('href', n.get('{http://www.w3.org/1999/xlink}href', ''))[1:]
                  for n in root.iter() if tag(n) == 'use'}
    nodes, parts = {}, []
    def safe_group(node):
        return all(tag(n) in DRAW | {'g', 'title', 'desc'} and n.get('id') not in references
                   for n in node.iter())
    def walk(node, path, depth, inherited):
        kind = tag(node)
        if kind in SKIP or node.get('id') in references: return
        style = attrs(node, inherited)
        if style.get('display') == 'none' or style.get('visibility') == 'hidden': return
        key = 'n'+'.'.join(map(str, path))
        if kind in DRAW or kind == 'g' and safe_group(node) and any(tag(n) in DRAW for n in node.iter()):
            title = next((n.text for n in node if tag(n) == 'title' and n.text), None)
            name = node.get('aria-label') or title or node.get('id')
            nodes[key] = node
            parts.append(dict(key=key, kind=kind, depth=depth,
                              label=LABELS[kind]+(' · '+name if name else ' '+str(len(parts)+1))))
        if kind in ('svg', 'g'):
            for index, child in enumerate(node): walk(child, path+[index], depth+(kind=='g'), style)
    for index, child in enumerate(root): walk(child, [index], 0, attrs(root))
    return nodes, parts


def graphic_info(root):
    _, parts = graphic_index(root)
    def tree(node):
        return [node.tag, sorted(node.attrib.items()), node.text, node.tail, [tree(n) for n in node]]
    fingerprint = hashlib.sha256(json.dumps(tree(root), ensure_ascii=False).encode()).hexdigest()
    return dict(svgSha256=fingerprint, items=parts)


def validate_parts(value):
    if not isinstance(value, dict) or set(value) != {'svgSha256', 'styles'}:
        raise ValueError('无效的图形部件草稿')
    if not isinstance(value['svgSha256'], str) or not re.fullmatch(r'[0-9a-f]{64}', value['svgSha256']):
        raise ValueError('缺少图形源版本')
    if not isinstance(value['styles'], dict):
        raise ValueError('无效的部件样式')
    for key, style in value['styles'].items():
        if not isinstance(key, str) or not re.fullmatch(r'n\d+(?:\.\d+)*', key):
            raise ValueError('无效的部件标识')
        if not isinstance(style, dict) or set(style)-{'fill', 'stroke', 'strokeWidth'}:
            raise ValueError('不支持的部件样式字段')
        for field, setting in style.items():
            if field in ('fill', 'stroke'):
                if not isinstance(setting, str) or not re.fullmatch(r'#[0-9a-fA-F]{6}|none', setting) and not (field == 'fill' and re.fullmatch(r'url\(#[A-Za-z_][\w.-]*\)',setting)):
                    raise ValueError('部件颜色必须为 #RRGGBB 或 none')
            elif type(setting) not in (int, float) or not math.isfinite(setting) or not 0 <= setting <= 10000:
                raise ValueError('无效的部件线宽')


def part_styles(root, value):
    if value is None: return {}
    validate_parts(value)
    if graphic_info(root)['svgSha256'] != value['svgSha256']:
        raise ValueError('源SVG已变化，请重新打开图层并重选部件，避免修改错位')
    nodes, _ = graphic_index(root)
    if set(value['styles'])-set(nodes):
        raise ValueError('部件不存在或不支持独立编辑')
    result = {}
    # 遍历顺序保证整层 → 外组 → 内组 → 单个形状；更具体的覆盖不受用户操作先后影响。
    for key, node in nodes.items():
        style = value['styles'].get(key, {})
        if not style: continue
        for child in node.iter():
            if tag(child) in DRAW:
                result.setdefault(child, {}).update(style)
    return result


def highlight_part(root, key):
    preview = copy.deepcopy(root)
    nodes, _ = graphic_index(preview)
    if key not in nodes: raise ValueError('无法定位该部件')
    for node in nodes[key].iter():
        if tag(node) not in DRAW: continue
        style = attrs(node)
        update = {'stroke':'#E58B00', 'stroke-width':'2', 'stroke-opacity':'1',
                  'fill':'#FFE39B' if style.get('fill') != 'none' else 'none', 'fill-opacity':'0.85'}
        inline = dict(p.split(':', 1) for p in node.get('style', '').split(';') if ':' in p)
        inline = {k.strip(): v.strip() for k, v in inline.items()}
        for name, value in update.items():
            node.set(name, value)
            if name in inline: inline[name] = value
        if inline: node.set('style', ';'.join(k+':'+v for k, v in inline.items()))
    return ET.tostring(preview, encoding='unicode')
