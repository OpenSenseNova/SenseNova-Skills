"""MathJax 结构与通用选区字效转 Office Math；不支持的结构显式回退。"""
import copy
import math
import xml.etree.ElementTree as ET

try:
    from .pptx_text_glow import shadow_key
except ImportError:
    from pptx_text_glow import shadow_key

NS = {'a': 'http://schemas.openxmlformats.org/drawingml/2006/main',
      'p': 'http://schemas.openxmlformats.org/presentationml/2006/main',
      'm': 'http://schemas.openxmlformats.org/officeDocument/2006/math',
      'a14': 'http://schemas.microsoft.com/office/drawing/2010/main',
      'mc': 'http://schemas.openxmlformats.org/markup-compatibility/2006'}
for prefix, uri in NS.items():
    ET.register_namespace(prefix, uri)


class UnsupportedMath(ValueError):
    pass


def node(name, parent=None, **attrs):
    prefix, local = name.split(':')
    value = ET.Element('{'+NS[prefix]+'}'+local, {key: str(value) for key, value in attrs.items()})
    if parent is not None:
        parent.append(value)
    return value


def setting(name, parent, value):
    return node('m:'+name, parent, **{'{'+NS['m']+'}val': value})


def color(parent, value, opacity=1):
    if not isinstance(value, str) or len(value) != 7 or not value.startswith('#'):
        raise UnsupportedMath('Native math requires RGB paint colors')
    try:
        int(value[1:], 16)
    except ValueError as error:
        raise UnsupportedMath('Native math requires RGB paint colors') from error
    c = node('a:srgbClr', parent, val=value[1:].upper())
    if opacity != 1:
        node('a:alpha', c, val=round(opacity*100000))


class MathWriter:
    wrappers = {'math', 'inferredMrow', 'mrow', 'mstyle', 'TeXAtom', 'mtd'}
    operators = set('∫∬∭∮∯∰∑∏⋃⋂')
    relations = set('=<>≤≥≠≈≡∈∉→⇒')
    variants = {'normal': ('p', None), 'italic': ('i', None), 'bold': ('b', None),
                'bold-italic': ('bi', None), 'double-struck': ('p', 'double-struck'),
                'script': ('i', 'script'), 'bold-script': ('bi', 'script'),
                'fraktur': ('p', 'fraktur'), 'bold-fraktur': ('b', 'fraktur'),
                'sans-serif': ('p', 'sans-serif'), 'monospace': ('p', 'monospace')}

    def __init__(self, glows, opacity=1, material_fill=None):
        self.glows, self.opacity, self.material_fill = glows, opacity, material_fill

    def properties(self, token):
        paint = token['paint']
        if paint.get('text_decoration'):
            raise UnsupportedMath('Native math decoration mapping is unavailable')
        sz = round(token['font_size_px']*75)
        if not 100 <= sz <= 400000:
            raise UnsupportedMath('Native math size exceeds DrawingML limits')
        rp = node('a:rPr', lang='en-US', sz=sz, dirty=0)
        stroke = paint.get('stroke')
        if stroke:
            if stroke.get('gradient'):
                raise UnsupportedMath('Native math cannot preserve shared stroke gradient coordinates')
            width = stroke['width_px']
            if stroke.get('paint_order', 'stroke_below') == 'stroke_below':
                if stroke.get('opacity', 1) != 1 or paint.get('fill_opacity', 1) != 1:
                    raise UnsupportedMath('Translucent stroke-below math requires SVG compositing')
                width /= 2
            ln = node('a:ln', rp, w=round(width*9525))
            color(node('a:solidFill', ln), stroke['color'], stroke.get('opacity', 1)*self.opacity)
            node('a:round', ln)
        gradient = paint.get('fill_gradient')
        if gradient:
            # SVG 按整条内容坐标定义渐变，原生数学 run 渐变不能保持这一公共坐标。
            raise UnsupportedMath('Native math cannot preserve a shared SVG gradient coordinate system')
        material = self.material_fill(paint) if callable(self.material_fill) else self.material_fill
        if paint.get('pattern_asset'):
            if material is None:
                raise UnsupportedMath('Native math texture resource is missing')
            fill = copy.deepcopy(material)
            alpha = paint.get('fill_opacity', 1)*self.opacity
            if alpha != 1:
                node('a:alphaModFix', fill.find('a:blip', NS), amt=round(alpha*100000))
            rp.append(fill)
        else:
            color(node('a:solidFill', rp), paint['color'], paint.get('fill_opacity', 1)*self.opacity)
        shadows = paint.get('text_shadow') or []
        effects = node('a:effectLst', rp) if shadows else None
        seen_effects = set()
        for shadow in shadows:
            effect_kind = 'shadow' if shadow['offset_x_px'] or shadow['offset_y_px'] else 'glow'
            if effect_kind in seen_effects:
                raise UnsupportedMath('Multiple native math effects of the same type require SVG compositing')
            seen_effects.add(effect_kind)
            dx, dy = shadow['offset_x_px'], shadow['offset_y_px']
            if dx or dy:
                if shadow.get('spread_px'):
                    raise UnsupportedMath('Offset expanded math shadow is not mapped natively')
                effect = node('a:outerShdw', effects, blurRad=round(shadow['blur_px']*9525),
                              dist=round(math.hypot(dx, dy)*9525), dir=round(math.degrees(math.atan2(dy, dx)) % 360*60000),
                              algn='ctr', rotWithShape=0)
                color(effect, shadow['color'], shadow.get('opacity', 1)*self.opacity)
            else:
                fit = self.glows.get(shadow_key(shadow))
                if fit is None:
                    raise UnsupportedMath('Missing SVG alpha calibration for math glow')
                glow = node('a:glow', effects, rad=round(fit['radius_px']*9525))
                color(glow, shadow['color'], fit['opacity']*self.opacity)
        node('a:latin', rp, typeface='Cambria Math')
        return rp

    def control(self, parent, token):
        node('m:ctrlPr', parent).append(self.properties(token))

    def run(self, token):
        text = token.get('text', '')
        if token['kind'] == 'mspace':
            width = token['attributes'].get('width', '0em')
            spaces = {'0em': '', '0.167em': '\u2009', '0.222em': '\u2005', '0.278em': '\u2005',
                      '0.333em': '\u2004', '1em': '\u2003', '2em': '\u2003\u2003'}
            if width not in spaces:
                raise UnsupportedMath('Unsupported explicit math spacing: '+str(width))
            text = spaces[width]
        if not text:
            return []
        variant = token.get('mathvariant') or 'normal'
        if variant not in self.variants:
            raise UnsupportedMath('Unsupported math variant: '+variant)
        style, script = self.variants[variant]
        r = node('m:r'); rp = node('m:rPr', r)
        if script:
            setting('scr', rp, script)
        setting('sty', rp, style)
        r.append(self.properties(token))
        node('m:t', r, **{'{http://www.w3.org/XML/1998/namespace}space': 'preserve'}).text = text
        return [r]

    def unwrap(self, token):
        while token['kind'] in self.wrappers and len(token.get('children', [])) == 1:
            token = token['children'][0]
        return token

    def nary(self, token):
        token = self.unwrap(token)
        base = token['children'][0] if token['kind'] in ('msub', 'msup', 'msubsup', 'munder', 'mover', 'munderover') else token
        base = self.unwrap(base)
        if base.get('text') not in self.operators:
            return None
        children, kind = token.get('children', []), token['kind']
        sub = children[1] if kind in ('msub', 'msubsup', 'munder', 'munderover') else None
        sup = children[2] if kind in ('msubsup', 'munderover') else children[1] if kind in ('msup', 'mover') else None
        return base, sub, sup, kind in ('munder', 'mover', 'munderover')

    def sequence(self, children):
        result, i = [], 0
        while i < len(children):
            item = children[i]; large = self.nary(item)
            if not large:
                result.extend(self.convert(item)); i += 1; continue
            base, sub, sup, limits = large
            j = i+1
            while j < len(children) and self.unwrap(children[j]).get('text') not in self.relations:
                j += 1
            element = node('m:nary'); props = node('m:naryPr', element)
            setting('chr', props, base['text']); setting('limLoc', props, 'undOvr' if limits else 'subSup')
            setting('grow', props, 1); setting('subHide', props, int(sub is None)); setting('supHide', props, int(sup is None))
            self.control(props, base)
            for name, value in [('sub', sub), ('sup', sup)]:
                slot = node('m:'+name, element)
                if value:
                    slot.extend(self.convert(value))
            node('m:e', element).extend(self.sequence(children[i+1:j]))
            result.append(element); i = j
        return result

    def convert(self, token):
        kind, children, attrs = token['kind'], token.get('children', []), token['attributes']
        if kind in ('mi', 'mn', 'mo', 'mtext', 'mspace'):
            return self.run(token)
        if kind in self.wrappers:
            if len(children) >= 2 and children[0].get('text') in ('{', '(', '[', '|', '‖') and children[-1].get('text') in ('', '}', ')', ']', '|', '‖') and children[-1]['attributes'].get('stretchy'):
                d = node('m:d'); pr = node('m:dPr', d)
                setting('begChr', pr, children[0]['text']); setting('endChr', pr, children[-1]['text']); setting('grow', pr, 1)
                self.control(pr, children[0]); node('m:e', d).extend(self.sequence(children[1:-1])); return [d]
            return self.sequence(children)
        if kind == 'mfrac':
            f = node('m:f'); pr = node('m:fPr', f)
            setting('type', pr, 'skw' if attrs.get('bevelled') else 'noBar' if str(attrs.get('linethickness')) in ('0', '0px') else 'bar')
            self.control(pr, token)
            node('m:num', f).extend(self.convert(children[0])); node('m:den', f).extend(self.convert(children[1])); return [f]
        if kind in ('msqrt', 'mroot'):
            rad = node('m:rad'); pr = node('m:radPr', rad); setting('degHide', pr, int(kind == 'msqrt')); self.control(pr, token)
            degree = node('m:deg', rad)
            if kind == 'mroot':
                degree.extend(self.convert(children[1]))
            node('m:e', rad).extend(self.convert(children[0])); return [rad]
        if kind in ('msub', 'msup', 'msubsup'):
            name = {'msub': 'sSub', 'msup': 'sSup', 'msubsup': 'sSubSup'}[kind]
            s = node('m:'+name); self.control(node('m:'+name+'Pr', s), token)
            node('m:e', s).extend(self.convert(children[0]))
            if kind in ('msub', 'msubsup'):
                node('m:sub', s).extend(self.convert(children[1]))
            if kind in ('msup', 'msubsup'):
                node('m:sup', s).extend(self.convert(children[-1]))
            return [s]
        if kind == 'mtable':
            matrix = node('m:m'); pr = node('m:mPr', matrix); self.control(pr, token)
            counts = {len(row.get('children', [])) for row in children}
            if len(counts) != 1 or not counts or 0 in counts:
                raise UnsupportedMath('Uneven math matrix cells')
            for row in children:
                if row['kind'] != 'mtr':
                    raise UnsupportedMath('Labelled math tables are not supported')
                mr = node('m:mr', matrix)
                for cell in row['children']:
                    node('m:e', mr).extend(self.convert(cell))
            return [matrix]
        raise UnsupportedMath('Unsupported mathematical structure: '+kind)


def append_native_math(slide, group, layer, line, origin, *, fallback, glows=None, material_fill=None):
    glows = glows or {}
    identity = line.get('content_id', 'formula')
    record = line.get('native_math') or {}
    if record.get('version') != 1 or record.get('source') != line['text'] or not record.get('tree'):
        raise UnsupportedMath(record.get('unsupported_reason', 'Native math metadata missing or stale; regenerate the layer'))
    if line.get('skew_x_deg'):
        raise UnsupportedMath('Native Office Math cannot preserve SVG shear')
    writer = MathWriter(glows, layer.get('editor', {}).get('opacity', 1)*line.get('opacity', 1), material_fill)
    math_parts = writer.convert(record['tree'])
    # 先完整转换，成功后才加入页面，避免回退时遗留半个公式。
    alternate = node('mc:AlternateContent')
    choice = node('mc:Choice', alternate, Requires='a14')
    shape = node('p:sp', choice); slide.identity(shape, layer['boxId']+' '+identity+' native equation', textbox=True)
    props = node('p:spPr', shape)
    frame = record['frame']
    slide.xfrm(props, frame['x']-origin[0], frame['y']-origin[1], max(1, frame['width']), max(1, frame['height']),
               **({'rot': round(frame['rotation_deg']*60000)} if frame.get('rotation_deg') else {}))
    node('a:avLst', node('a:prstGeom', props, prst='rect')); node('a:noFill', props)
    body = node('p:txBody', shape)
    node('a:noAutofit', node('a:bodyPr', body, wrap='none', lIns=0, rIns=0, tIns=0, bIns=0, anchor='ctr'))
    node('a:lstStyle', body); paragraph = node('a:p', body); node('a:pPr', paragraph, algn='l')
    para = node('m:oMathPara', node('a14:m', paragraph)); setting('jc', node('m:oMathParaPr', para), 'left')
    node('m:oMath', para).extend(math_parts); node('a:endParaRPr', paragraph, lang='en-US', sz=round(line['font_size_px']*75))
    slide.image(node('mc:Fallback', alternate), layer, *fallback, layer['boxId']+' formula compatibility preview')
    group.append(alternate)
    slide.fonts.add('Cambria Math')
    slide.warn(layer, 'Native Office Math uses Cambria Math; SVG glyph layout and fitted glow remain approximate')
    return dict(content_id=identity, representation='native_math', source_format='formula',
                editableFormula=True, textureFill=any(part.find('.//a:blipFill', NS) is not None for part in math_parts), objectType='textbox', compatibilityPreview=True,
                editable=True, source=line['text'], glow_fits=[dict(color=key[0], **value) for key, value in glows.items()])
