"""只读汇总当前SVG样式，不把无法可靠解析的值写成编辑覆盖。"""
import base64
import binascii
from functools import lru_cache
import io
import re
from fontTools.ttLib import TTFont, TTLibError

try:
    from .editor_graphic_parts import DRAW, SKIP, attrs, graphic_index, tag
except ImportError:
    from editor_graphic_parts import DRAW, SKIP, attrs, graphic_index, tag

FIELDS = {'fontFamily': 'font-family', 'fontSize': 'font-size', 'fontWeight': 'font-weight',
          'fill': 'fill', 'stroke': 'stroke', 'strokeWidth': 'stroke-width'}
DEFAULTS = {'fill': 'black', 'stroke': 'none', 'stroke-width': '1', 'font-weight': '400'}


@lru_cache(maxsize=8)
def display_family(data):
    with TTFont(io.BytesIO(data), lazy=True) as font:
        return font['name'].getDebugName(16) or font['name'].getDebugName(1)


def inspect_properties(root, kind, part=None, fonts=None, block=None):
    nodes, _ = graphic_index(root)
    if part and part not in nodes:
        raise ValueError('无法读取该部件属性')
    scope = set(nodes[part].iter()) if part else set((root if block is None else block).iter())
    fields = list(FIELDS) if kind == 'text' else ['fill', 'stroke', 'strokeWidth']
    values = {field: [] for field in fields}
    css = ''.join(n.text or '' for n in root.iter() if tag(n) == 'style')
    if fonts is None:
        font_names = {}
        for family, encoded in re.findall(r"font-family:\s*[\"']([^\"']+)[\"'];src:url\([\"']data:font/(?:ttf|otf);base64,([A-Za-z0-9+/=]+)", css):
            try:
                name = display_family(base64.b64decode(encoded, validate=True))
                if name: font_names[family] = name
            except (binascii.Error, TTLibError, KeyError):
                pass
    else:
        font_names = {alias: display_family(data) or family for alias, (family, data) in fonts.items()}
    css = re.sub(r'/\*.*?\*/', '', css, flags=re.S)
    css = re.sub(r'@font-face\s*\{[^}]*\}', '', css, flags=re.S).strip()
    definitions = {n.get('id'): tag(n) for n in root.iter() if n.get('id')}

    def read_value(style, field):
        name = FIELDS[field]
        if field.startswith('font') and 'font' in style: return None
        value = style.get(name, DEFAULTS.get(name))
        if field == 'fontWeight':
            axis = re.search(r'''["']wght["']\s+([-+\d.eE]+)''', style.get('font-variation-settings', ''))
            if axis: value = axis[1]
            value = {'normal':'400', 'bold':'700'}.get(value, value)
        if value is None or css or re.search(r'\b(var\(|calc\(|revert|unset|initial|inherit|currentColor)', value):
            return None
        if field in ('fontSize', 'strokeWidth', 'fontWeight') and not re.fullmatch(r'[-+\d.eE]+(?:px)?', value):
            return None
        if field in ('fill', 'stroke') and value.startswith('url('):
            ref = re.fullmatch(r'''url\(["']?#([^\s"')]+)["']?\)''', value)
            paint = definitions.get(ref[1]) if ref else None
            label = {'linearGradient':'线性渐变', 'radialGradient':'径向渐变', 'pattern':'平铺纹样'}.get(paint)
            return label+' · '+value if label else None
        if field == 'fontFamily' and value.strip("\"'") in font_names:
            return font_names[value.strip("\"'")]+ '（内嵌字体）'
        return value

    def walk(node, parent):
        if tag(node) in SKIP: return
        own = attrs(node)
        style = dict(parent)
        for name, value in own.items():
            if value != 'inherit': style[name] = value
        if style.get('display') == 'none': return
        visible = style.get('visibility') not in ('hidden', 'collapse')
        text = tag(node) in ('text', 'tspan') and ((node.text or '').strip() or any((c.tail or '').strip() for c in node))
        if node in scope and visible and (text if kind == 'text' else tag(node) in DRAW):
            for field in fields: values[field].append(read_value(style, field))
        for child in node: walk(child, style)

    walk(root, {})
    result = {}
    for field, entries in values.items():
        unique = list(dict.fromkeys(entries))
        if not entries or None in unique: result[field] = {'status': 'unknown'}
        elif len(unique) > 1: result[field] = {'status': 'mixed', 'values':unique}
        else: result[field] = {'status': 'value', 'value': unique[0]}
    return result
