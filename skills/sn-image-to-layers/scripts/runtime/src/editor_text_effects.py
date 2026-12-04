"""编辑器字效覆盖：省略保留源效果，显式空值关闭，原资产始终不变。"""
import base64
import math
import re
import xml.etree.ElementTree as ET

import uharfbuzz as hb

if __package__:
    from .vector_asset import graphic_filter
else:
    from vector_asset import graphic_filter

SVG = 'http://www.w3.org/2000/svg'
DECORATIONS = ('underline', 'line-through', 'overline')


def tag(node):
    return node.tag.split('}')[-1]


def attributes(node, parent=None):
    result = {**(parent or {}), **node.attrib}
    result.update(p.split(':', 1) for p in node.get('style', '').split(';') if ':' in p)
    return {k.strip(): v.strip() for k, v in result.items()}


def set_attribute(node, name, value):
    node.set(name, str(value))
    style = dict(p.split(':', 1) for p in node.get('style', '').split(';') if ':' in p)
    style = {k.strip(): v.strip() for k, v in style.items()}
    if name in style:
        style[name] = str(value)
        node.set('style', ';'.join(k+':'+v for k, v in style.items()))


def text_nodes(root):
    result = []
    def walk(node, inherited, inside=False):
        style = attributes(node, inherited)
        inside = inside or tag(node) == 'text'
        if inside and tag(node) in ('text', 'tspan'):
            result.append((node, style))
        for child in node:
            if tag(child) not in ('defs', 'style'): walk(child, style, inside)
    walk(root, {})
    return result


def validate_effects(value):
    def fields(obj, names):
        if not isinstance(obj, dict) or set(obj)-set(names):
            raise ValueError('不支持的文字效果字段')
    def number(v, low, high):
        if type(v) not in (float, int) or not math.isfinite(v) or not low <= v <= high:
            raise ValueError('文字效果数值超出范围')
    def color(v):
        if not isinstance(v, str) or not re.fullmatch(r'#[0-9a-fA-F]{6}', v):
            raise ValueError('字效颜色必须为 #RRGGBB')
    fields(value, ('fill_opacity', 'stroke', 'text_shadow', 'text_decoration', 'fill_gradient'))
    if 'fill_opacity' in value: number(value['fill_opacity'], 0, 1)
    stroke = value.get('stroke')
    if stroke is not None:
        fields(stroke, ('color', 'width_px', 'opacity', 'paint_order','gradient'))
        color(stroke.get('color')); number(stroke.get('width_px'), .01, 1000)
        number(stroke.get('opacity', 1), 0, 1)
        if stroke.get('paint_order', 'stroke_below') not in ('stroke_below', 'stroke_above'):
            raise ValueError('无效的描边覆盖顺序')
    if 'text_decoration' in value:
        d = value['text_decoration']
        if not isinstance(d, list) or any(v not in DECORATIONS for v in d) or len(set(d)) != len(d):
            raise ValueError('无效的文字装饰线')
    if 'text_shadow' in value:
        shadows = value['text_shadow']
        if not isinstance(shadows, list) or len(shadows) > 2:
            raise ValueError('阴影或外发光最多两项')
        for shadow in shadows:
            fields(shadow, ('color', 'opacity', 'blur_px', 'offset_x_px', 'offset_y_px'))
            color(shadow.get('color')); number(shadow.get('opacity', 1), 0, 1)
            number(shadow.get('blur_px', 0), 0, 1000)
            for k in ('offset_x_px', 'offset_y_px'): number(shadow.get(k), -1000, 1000)
        if len(shadows)==2 and (shadows[0]['offset_x_px'] or shadows[0]['offset_y_px'] or any(s.get('blur_px',0)>512 for s in shadows)):
            raise ValueError('双层光影前项须零偏移，模糊半径至多512px')
    for gradient in (value.get('fill_gradient'), (stroke or {}).get('gradient')):
        if gradient is None: continue
        if gradient.get('type')=='radial':
            fields(gradient, ('type','colors','center','radius'))
            center=gradient.get('center')
            if not isinstance(center,list) or len(center)!=2: raise ValueError('径向渐变需要圆心')
            for v in center: number(v,0,1)
            number(gradient.get('radius'),.01,100)
        else:
            fields(gradient, ('angle','colors'))
            number(gradient.get('angle'),0,360)
        colors = gradient.get('colors')
        if not isinstance(colors, list) or len(colors) != 2:
            raise ValueError('双色渐变需要两个颜色')
        for c in colors: color(c)


def reference(value):
    match = re.fullmatch(r'url\(#([^)]+)\)', value or '')
    return match[1] if match else None


def effect_info(root, scope=None):
    """只读原效果供控件显示；不把识别出的默认值写进草稿。"""
    try:
        return read_effect_info(root, scope)
    except ValueError:
        # 旧SVG可能使用CSS单位或百分比；参数面板读取失败不应阻止原图层打开。
        return dict(values={}, mixed=[], unavailable=True)


def read_lights(filt):
    if filt is None: return []
    if len(filt)==1 and tag(filt[0])=='feDropShadow':
        s = attributes(filt[0])
        return [dict(color=s.get('flood-color','#000000'),opacity=float(s.get('flood-opacity',1)),
                     offset_x_px=float(s.get('dx',2)),offset_y_px=float(s.get('dy',2)),blur_px=float(s.get('stdDeviation',2))*2)]
    if filt.find('{*}feMerge') is not None:
        branches=graphic_filter(filt)['branches']
        return [dict(color=b['color'],opacity=b['opacity'],offset_x_px=b['dx'],offset_y_px=b['dy'],blur_px=b['sigma']*2)
                for b in reversed(branches)]
    return []


def read_gradient(grad):
    if grad is None or len(grad)<2 or tag(grad) not in ('linearGradient','radialGradient'): return None
    colors=[attributes(stop).get('stop-color','#000000') for stop in (grad[0],grad[-1])]
    if tag(grad)=='radialGradient':
        if grad.get('data-radius') is not None:
            return dict(type='radial',colors=colors,center=[float(grad.get('data-center-x')),float(grad.get('data-center-y'))],
                        radius=float(grad.get('data-radius')))
        return dict(type='radial',colors=colors,sourceCircle=[float(grad.get(k,0)) for k in ('cx','cy','r')])
    return dict(colors=colors,angle=math.degrees(math.atan2(float(grad.get('y2',0))-float(grad.get('y1',0)),
                float(grad.get('x2',1))-float(grad.get('x1',0)))) % 360)


def read_effect_info(root, scope=None):
    defs = {n.get('id'): n for n in root.iter() if n.get('id')}
    rows = []
    selected = set(scope.iter()) if scope is not None else None
    for node, style in text_nodes(root):
        if selected is not None and node not in selected: continue
        if not node.text or len(node) or style.get('data-emoji') == 'true': continue
        stroke = None
        if style.get('stroke', 'none') != 'none':
            stroke = dict(color=style['stroke'], width_px=float(style.get('stroke-width', 1)),
                          opacity=float(style.get('stroke-opacity', 1)),
                          paint_order='stroke_below' if style.get('paint-order', '').startswith('stroke') else 'stroke_above')
            outline = read_gradient(defs.get(reference(style['stroke'])))
            if outline:
                stroke.update(color=outline['colors'][0],gradient=outline)
        shadow = read_lights(defs.get(reference(style.get('filter'))))
        gradient = read_gradient(defs.get(reference(style.get('fill'))))
        rows.append(dict(fill_opacity=float(style.get('fill-opacity', 1)), stroke=stroke, text_shadow=shadow,
                         text_decoration=[v for v in DECORATIONS if v in (style.get('text-decoration','')+' '+style.get('data-decoration-kinds','')).split()],
                         fill_gradient=gradient))
    values = rows[0] if rows else {}
    mixed = [k for k in values if any(row[k] != values[k] for row in rows)]
    return dict(values=values, mixed=mixed)


def gradient_bounds(root, text, inherited, fonts=None):
    # 使用内嵌字形的真实轮廓测量整行，避免按每个片段重复渐变或使用图层空白范围。
    if fonts is None:
        fonts = {}
        for node in root.iter():
            if tag(node) == 'style':
                for family, encoded in re.findall(r'font-family:\s*["\']([^"\']+)["\'];src:url\(["\']data:font/(?:ttf|otf);base64,([A-Za-z0-9+/=]+)', node.text or ''):
                    fonts[family] = base64.b64decode(encoded)
    else:
        fonts = {alias: data for alias, (family, data) in fonts.items()}
    style = attributes(text, inherited)
    if style.get('writing-mode', 'horizontal-tb') != 'horizontal-tb' or style.get('direction', 'ltr') != 'ltr':
        raise ValueError('渐变编辑暂限横排文字')
    spans = list(text) if len(text) else [text]
    if any(tag(s) != 'tspan' or len(s) for s in spans) and spans != [text]:
        raise ValueError('渐变编辑暂不支持嵌套文字片段')
    x, y = float(text.get('x', 0)), float(text.get('y', 0))
    boxes = []
    for span in spans:
        s = attributes(span, style)
        if any(k in s for k in ('dx', 'dy', 'rotate', 'textLength', 'lengthAdjust')):
            raise ValueError('渐变编辑暂不支持特殊逐字定位')
        flags = s.get('font-feature-settings','normal')
        if flags not in ('normal','none') and not re.fullmatch(r'''["']vert["'] 1,["']vrt2["'] [01]''', flags):
            raise ValueError('渐变编辑暂不支持竖排字形或特殊字体特性')
        data = fonts.get(s.get('font-family', '').strip('"\''))
        if data is None: raise ValueError('渐变需要可测量的内嵌字体，请保留原字体后重试')
        face = hb.Face(data); font = hb.Font(face)
        axes = {k: float(v) for k, v in re.findall(r'["\'](\w{4})["\']\s*([-+\d.eE]+)', s.get('font-variation-settings', ''))}
        axes.setdefault('wght', float(s.get('font-weight', 400))); font.set_variations(axes)
        size = float(s.get('font-size', 16))/face.upem
        x = float(span.get('x', x)); y = float(span.get('y', y))
        content = span.text or ''
        if not content: continue
        buffer = hb.Buffer(); buffer.add_str(content); buffer.guess_segment_properties()
        features = {k:bool(int(v)) for k,v in re.findall(r'''["'](vert|vrt2)["'] ([01])''',flags)}
        if s.get('font-kerning') == 'none': features['kern'] = False
        if s.get('font-variant-ligatures') == 'none': features.update(liga=False, clig=False)
        hb.shape(font, buffer, features)
        if buffer.direction != 'ltr' or any(g.codepoint == 0 for g in buffer.glyph_infos):
            raise ValueError('当前文字无法可靠测量渐变范围')
        spacing = float(s.get('letter-spacing', 0))
        word = s.get('word-spacing','normal')
        word = 0 if word=='normal' else float(word.removesuffix('px'))
        for glyph, pos in zip(buffer.glyph_infos, buffer.glyph_positions):
            ink = font.get_glyph_extents(glyph.codepoint)
            if ink and ink.width and ink.height:
                left = x+(pos.x_offset+ink.x_bearing)*size
                top = y-(pos.y_offset+ink.y_bearing)*size
                boxes.append((left, top, left+ink.width*size, top-ink.height*size))
            x += pos.x_advance*size+spacing
            if content[glyph.cluster] in ' \u00a0': x += word
    if not boxes: raise ValueError('空文字没有可编辑的渐变范围')
    return min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)


def apply_effects(root, effects, warnings, fonts=None, scope=None):
    if not effects: return root
    validate_effects(effects)
    selected = set(scope.iter()) if scope is not None else set(root.iter())
    nodes = [(node, attrs) for node, attrs in text_nodes(root) if node in selected]
    defs_by_id = {n.get('id'): n for n in root.iter() if n.get('id')}
    defs = next((n for n in root if tag(n) == 'defs'), None)
    def definition(kind):
        nonlocal defs
        if defs is None: defs = ET.SubElement(root, '{'+SVG+'}defs')
        index = 0
        while f'editor-{kind}-{index}' in defs_by_id: index += 1
        node = ET.SubElement(defs, '{'+SVG+'}'+kind, id=f'editor-{kind}-{index}')
        defs_by_id[node.get('id')] = node
        return node
    for group in selected:
        if group.get('data-decorated-line')!='true': continue
        for band in list(group):
            kind = band.get('data-decoration-kind')
            if kind is None: continue
            if 'text_decoration' in effects and kind not in effects['text_decoration']:
                group.remove(band)
            elif 'fill_opacity' in effects:
                band.set('fill-opacity',str(effects['fill_opacity']))
    for node, style in nodes:
        if style.get('data-emoji') == 'true':
            for key, names in {'stroke':('stroke', 'stroke-width', 'stroke-opacity', 'paint-order'),
                               'fill_opacity':('fill-opacity',), 'fill_gradient':('fill',),
                               'text_decoration':('text-decoration',)}.items():
                if key in effects:
                    defaults = {'stroke':'none', 'stroke-width':'0', 'stroke-opacity':'1', 'paint-order':'normal',
                                'fill-opacity':'1', 'fill':'#000000', 'text-decoration':'none'}
                    for name in names: set_attribute(node, name, style.get(name, defaults[name]))
            continue
        if 'fill_opacity' in effects: set_attribute(node, 'fill-opacity', effects['fill_opacity'])
        if 'stroke' in effects:
            stroke = effects['stroke']
            for name, value in {'stroke':stroke['color'] if stroke else 'none',
                                'stroke-width':stroke['width_px'] if stroke else 0,
                                'stroke-opacity':stroke.get('opacity', 1) if stroke else 1,
                                'stroke-linejoin':'round',
                                'paint-order':'stroke' if stroke and stroke.get('paint_order', 'stroke_below') == 'stroke_below' else 'normal'}.items():
                set_attribute(node, name, value)
        if 'text_decoration' in effects:
            requested = effects['text_decoration']
            custom = [v for v in style.get('data-decoration-kinds','').split() if v in requested]
            if 'data-decoration-kinds' in node.attrib:
                node.set('data-decoration-kinds',' '.join(custom))
                if 'underline' not in custom: node.attrib.pop('data-native-underline',None)
            native = [v for v in requested if v not in custom]
            set_attribute(node,'text-decoration',(' '.join(native) or 'none') if not len(node) else 'none')
        if 'fill_gradient' in effects and effects['fill_gradient'] is None:
            gradient = defs_by_id.get(reference(style.get('fill')))
            if gradient is not None and tag(gradient) in ('linearGradient','radialGradient') and len(gradient):
                set_attribute(node, 'fill', attributes(gradient[0]).get('stop-color', '#000000'))
    parents = {child: parent for parent in root.iter() for child in parent}
    for paint, gradient in [('fill',effects.get('fill_gradient')),('stroke',(effects.get('stroke') or {}).get('gradient'))]:
        if not gradient: continue
        if not any(n.text and not len(n) and s.get('data-emoji') != 'true' for n,s in nodes):
            raise ValueError('纯emoji或空文字不支持渐变')
        scopes = {}
        for text, inherited in nodes:
            if tag(text) != 'text' or inherited.get('data-emoji')=='true' or not ''.join(text.itertext()).strip(): continue
            box = gradient_bounds(root,text,inherited,fonts)
            parent = parents[text]
            matrix = (1,0,0,1,0,0)
            if parent.get('aria-label') is not None:
                match = re.fullmatch(r'matrix\(([^)]+)\)',text.get('transform',''))
                if not match: raise ValueError('逐字定位缺少字形变换')
                matrix = tuple(map(float,match[1].split()))
                if len(matrix)!=6 or matrix[:4] not in [(1,0,0,1),(0,1,-1,0)]: raise ValueError('逐字定位的字形变换不受支持')
            scopes.setdefault(parent if parent.get('aria-label') is not None else text,[]).append((text,box,matrix))
        for parts in scopes.values():
            corners=[]
            for _,(l,t,r,b),(a,b1,c,d,tx,ty) in parts:
                corners.extend((a*x+c*y+tx,b1*x+d*y+ty) for x in (l,r) for y in (t,b))
            left,right=min(x for x,y in corners),max(x for x,y in corners)
            top,bottom=min(y for x,y in corners),max(y for x,y in corners)
            w,h=right-left,bottom-top
            for text,_,(a,b,c,d,tx,ty) in parts:
                def local(x,y):
                    return a*(x-tx)+b*(y-ty),c*(x-tx)+d*(y-ty)
                if gradient.get('type')=='radial':
                    u,v=gradient['center']
                    x,y=local(left+u*w,top+v*h)
                    grad=definition('radialGradient')
                    grad.attrib.update(cx=str(x),cy=str(y),r=str(gradient['radius']*min(w,h)))
                    grad.attrib.update({'data-center-x':str(u),'data-center-y':str(v),'data-radius':str(gradient['radius'])})
                else:
                    angle=math.radians(gradient['angle'])
                    dx,dy=math.cos(angle),math.sin(angle)
                    radius=(abs(dx)*w+abs(dy)*h)/2
                    cx,cy=left+w/2,top+h/2
                    x1,y1=local(cx-dx*radius,cy-dy*radius)
                    x2,y2=local(cx+dx*radius,cy+dy*radius)
                    grad=definition('linearGradient')
                    grad.attrib.update(x1=str(x1),y1=str(y1),x2=str(x2),y2=str(y2))
                grad.set('gradientUnits','userSpaceOnUse')
                for i,color in enumerate(gradient['colors']):
                    ET.SubElement(grad,'{'+SVG+'}stop',offset=str(i),attrib={'stop-color':color})
                for n in text.iter():
                    if tag(n) in ('text','tspan') and n.get('data-emoji')!='true':
                        set_attribute(n,paint,'url(#'+grad.get('id')+')')
    if 'text_shadow' in effects:
        for node in list(root.iter()):
            if node not in selected:
                if scope is None or scope not in node.iter() or not reference(attributes(node).get('filter')): continue
                if any(tag(n)=='text' and n not in selected for n in node.iter()):
                    raise ValueError('文本块与其他文字共用上级滤镜，无法单独替换该阴影')
            value = attributes(node).get('filter')
            if not value or value == 'none': continue
            if tag(node) != 'tspan' and not any(tag(n) == 'text' for n in node.iter()): continue
            if any(tag(n) in ('path', 'rect', 'circle', 'ellipse', 'polygon', 'polyline', 'image') and n.get('data-decoration-span') is None for n in node.iter()):
                raise ValueError('文字与图形共用滤镜，暂不替换其阴影')
            filt = defs_by_id.get(reference(value))
            if not read_lights(filt):
                raise ValueError('此文字含复杂滤镜，暂不替换其阴影')
            node.attrib.pop('filter', None)
            if 'style' in node.attrib:
                node.set('style', ';'.join(p for p in node.get('style').split(';') if p.split(':', 1)[0].strip() != 'filter'))
        if effects['text_shadow']:
            lights = effects['text_shadow']
            filt = definition('filter')
            filt.attrib.update(filterUnits='userSpaceOnUse',primitiveUnits='userSpaceOnUse',x='0',y='0',width=root.get('width'),height=root.get('height'))
            filt.set('color-interpolation-filters','sRGB')
            def primitive(parent,name,attrs):
                return ET.SubElement(parent,'{'+SVG+'}'+name,{k:str(v) for k,v in attrs.items()})
            for i,s in enumerate(reversed(lights)):
                blur=s.get('blur_px',0)/2
                color={'flood-color':s['color'],'flood-opacity':s.get('opacity',1)}
                offset={'dx':s['offset_x_px'],'dy':s['offset_y_px']}
                if len(lights)==1:
                    primitive(filt,'feDropShadow',{**color,**offset,'stdDeviation':blur})
                else:
                    primitive(filt,'feGaussianBlur',{'in':'SourceAlpha','stdDeviation':blur,'result':f'b{i}'})
                    primitive(filt,'feOffset',{'in':f'b{i}',**offset,'result':f'o{i}'})
                    primitive(filt,'feFlood',{**color,'result':f'c{i}'})
                    primitive(filt,'feComposite',{'in':f'c{i}','in2':f'o{i}','operator':'in','result':f'l{i}'})
            if len(lights)==2:
                merge=primitive(filt,'feMerge',{})
                for source in ('l0','l1','SourceGraphic'): primitive(merge,'feMergeNode',{'in':source})
            targets = set()
            for n,_ in nodes:
                if tag(n)=='text':
                    parent = parents[n]
                    targets.add(parent if parent.get('aria-label') is not None or parent.get('data-decorated-line')=='true' else n)
            for text in targets:
                parent = parents[text]; ancestor = parent
                while ancestor is not root:
                    if ancestor.get('transform'):
                        raise ValueError('祖先分组带变换的文字暂不调整阴影')
                    ancestor = parents[ancestor]
                group = ET.Element('{'+SVG+'}g', filter='url(#'+filt.get('id')+')')
                index = list(parent).index(text); parent.remove(text); group.append(text); parent.insert(index, group)
    for node, style in text_nodes(root):
        if node not in selected: continue
        if not node.text or len(node) or style.get('data-emoji') == 'true': continue
        decorated = style.get('data-decoration-kinds') or style.get('text-decoration', 'none') not in ('none', '')
        if decorated and set(effects) & {'stroke', 'text_decoration', 'fill_gradient'}:
            if style.get('writing-mode', 'horizontal-tb') != 'horizontal-tb' or 'vert' in style.get('font-feature-settings', ''):
                raise ValueError('竖排文字暂不支持装饰线')
            if style.get('stroke', 'none') != 'none' or reference(style.get('fill')):
                raise ValueError('装饰线不能与描边或渐变同时编辑，请先关闭其中一项')
        if 'fill_opacity' in effects and effects['fill_opacity'] == 0 and style.get('stroke', 'none') == 'none':
            raise ValueError('填充透明度为0时需要描边，避免文字完全不可见')
    if effects.get('stroke') or effects.get('text_shadow'):
        warnings.append('字效保留原图层边界；较大的描边、阴影或发光可能被裁切，请检查预览。')
    return root
