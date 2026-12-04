"""将生成的 SVG 限定为图层内的绘制和字体引用。"""
import copy
import re
import xml.etree.ElementTree as ET

SVG = 'http://www.w3.org/2000/svg'
XLINK = 'http://www.w3.org/1999/xlink'
ET.register_namespace('', SVG)
ET.register_namespace('xlink', XLINK)
TAGS = set('pattern svg g defs style text tspan path rect circle ellipse line polyline polygon linearGradient radialGradient stop clipPath mask filter use title desc feBlend feColorMatrix feComponentTransfer feComposite feConvolveMatrix feDiffuseLighting feDisplacementMap feDistantLight feDropShadow feFlood feFuncA feFuncB feFuncG feFuncR feGaussianBlur feMerge feMergeNode feMorphology feOffset fePointLight feSpecularLighting feSpotLight feTile feTurbulence'.split())
PAINT = set('mask-type fill stroke color fill-opacity fill-rule clip-rule stroke-opacity stroke-width stroke-linecap stroke-linejoin stroke-dasharray stroke-dashoffset stroke-miterlimit opacity font-family font-style font-weight font-size font-stretch font-feature-settings font-optical-sizing font-variation-settings font-variant-ligatures font-kerning letter-spacing word-spacing text-anchor text-decoration text-decoration-line text-decoration-color text-decoration-style dominant-baseline alignment-baseline baseline-shift writing-mode text-orientation direction unicode-bidi white-space paint-order vector-effect visibility display clip-path mask filter flood-color flood-opacity stop-color stop-opacity color-interpolation color-interpolation-filters shape-rendering'.split())
ATTRIBUTES = PAINT | set('patternTransform patternUnits x y x1 y1 x2 y2 dx dy cx cy r rx ry fx fy fr width height d points transform viewBox preserveAspectRatio overflow pathLength textLength lengthAdjust rotate offset gradientUnits gradientTransform spreadMethod clipPathUnits maskUnits maskContentUnits filterUnits primitiveUnits in in2 result type values stdDeviation operator k1 k2 k3 k4 mode edgeMode radius slope intercept amplitude exponent scale baseFrequency numOctaves seed stitchTiles color space id class style role href'.split())
IDENT = r'[A-Za-z_][A-Za-z0-9_.:-]*'
LOCAL_URL = re.compile(r'''url\(\s*["']?#('''+IDENT+r''')["']?\s*\)''', re.I)
FACE = re.compile(r'''@font-face\s*\{\s*font-family:\s*["']([^"']+)["'];\s*src:\s*url\(["'](?:data:font/(?:ttf|otf);base64,[A-Za-z0-9+/=]+|(?:\.\./)*(?:scenes/)?fonts/[0-9a-f]{64}/[\w.-]+)["']\)(?:\s*format\(["']\w+["']\))?;\s*(?:font-weight:\s*[\d ]+;\s*)?(?:font-style:\s*(normal|italic|oblique);\s*)?\}''', re.I)


def parse_source(source):
    if re.search(r'<!\s*(DOCTYPE|ENTITY)', source, re.I):
        raise ValueError('SVG 含外部声明')
    return ET.fromstring(source)


def remove_font_faces(root, aliases):
    styles = {}
    for node in root.iter():
        if node.tag.split('}')[-1] != 'style':
            continue
        text = node.text or ''
        # 字体外置后样式块不再含 @font-face，先做子串判断可省掉整段正则。
        if '@font-face' not in text:
            continue
        def remove(match):
            alias = match[1]
            if alias not in aliases:
                raise ValueError('缺少字体资源 '+alias)
            styles.setdefault(alias, set()).add(match[2] or 'normal')
            return ''
        node.text = FACE.sub(remove, text)
    return styles


def sanitized(root, prefix, textures=None):
    root = copy.deepcopy(root)
    ids = {node.get('id') for node in root.iter() if 'id' in node.attrib}
    if any(not re.fullmatch(IDENT, name) for name in ids):
        raise ValueError('SVG 标识无效')

    def local_ref(name):
        if name not in ids:
            raise ValueError('SVG 引用超出图层')
        return '#'+prefix+name

    def value(text):
        result = LOCAL_URL.sub(lambda m: 'url('+local_ref(m[1])+')', text)
        rest = LOCAL_URL.sub('', result)
        if re.search(r'url\s*\(|@|\\|/\*|[{}<>]|(?:image|image-set|var|attr|expression)\s*\(', rest, re.I):
            raise ValueError('SVG 含不安全的样式引用')
        return result

    def declarations(text):
        result = []
        for decl in text.split(';'):
            if not decl.strip():
                continue
            prop, sep, setting = decl.partition(':')
            if not sep or prop.strip() not in PAINT:
                raise ValueError('SVG 样式属性超出范围')
            result.append(prop.strip()+':'+value(setting.strip()))
        return ';'.join(result)

    tile_images = {image for pattern in root.iter('{'+SVG+'}pattern') for image in pattern if image.tag == '{'+SVG+'}image'}
    for node in root.iter():
        tag = node.tag.removeprefix('{'+SVG+'}')
        if node in tile_images:
            href = node.get('href')
            if not textures or href not in textures or set(node.attrib) - {'id','href','width','height'} or len(node):
                raise ValueError('未登记或无效的图案素材')
        elif tag not in TAGS:
            raise ValueError('SVG 元素超出范围 '+tag)
        if tag == 'style' and (node.text or '').strip():
            # 允许局部类别的绘制样式，选择器限定在本图层的根内。
            rules = []
            for rule in node.text.strip().split('}'):
                if not rule.strip():
                    continue
                selector, sep, fields = rule.partition('{')
                if not sep or not re.fullmatch(r'\s*(?:\.[\w-]+|[a-zA-Z]+)\s*', selector):
                    raise ValueError('SVG 样式选择器超出范围')
                rules.append('svg[data-scope="'+prefix+'"] '+selector.strip()+'{'+declarations(fields)+'}')
            node.text = ''.join(rules)
        for key, text in list(node.attrib.items()):
            name = key.removeprefix('{'+XLINK+'}') if key == '{'+XLINK+'}href' else key
            if key == '{http://www.w3.org/XML/1998/namespace}space':
                continue
            if name not in ATTRIBUTES and not re.fullmatch(r'(data|aria)-[\w-]+', name):
                raise ValueError('SVG 属性超出范围 '+name)
            if name == 'href':
                if node in tile_images:
                    node.set(key, textures[text])
                    continue
                if not text.startswith('#'):
                    raise ValueError('SVG 含外部引用')
                node.set(key, local_ref(text[1:]))
            elif name == 'id':
                node.set(key, prefix+text)
            elif name == 'style':
                node.set(key, declarations(text))
            elif name in PAINT:
                node.set(key, value(text))
    root.set('data-scope', prefix)
    return ET.tostring(root, encoding='unicode')
