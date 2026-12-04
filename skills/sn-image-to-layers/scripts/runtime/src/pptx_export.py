"""Export generated layer scenes as native, independently editable PPTX objects.

The blank package is authored with @oai/artifact-tool. Runtime conversion only
needs existing Python dependencies; no Office installation or API calls.
"""
import copy
import hashlib
from itertools import groupby
import io
import json
import math
import os
from pathlib import Path
import re
import sys
import xml.etree.ElementTree as ET
from zipfile import ZipFile, ZIP_DEFLATED

from fontTools.pens.recordingPen import RecordingPen
from fontTools.svgLib.path import parse_path
from fontTools.ttLib import TTFont
from PIL import Image

try:
    from .vertical_text import vertical_block
    from .vector_asset import graphic_filter
    from .texture_asset import read_tile, raster_text_block
    from .font_coverage import TEXT_UNITS, text_face
    from .font_assets import layer_fonts
    from .emoji_font import render_cluster
    from .pptx_fonts import FontEmbedding, ligatures_change
    from .pptx_text_metrics import TextWidthCalibration
    from .text_effects import font_decoration_metrics
    from .editor_document import apply_drafts, edit_svg, load_scenes, read_drafts, verified_flow_lines, text_slots, text_blocks, svg_root
except ImportError:
    from vertical_text import vertical_block
    from vector_asset import graphic_filter
    from texture_asset import read_tile, raster_text_block
    from font_coverage import TEXT_UNITS, text_face
    from font_assets import layer_fonts
    from emoji_font import render_cluster
    from pptx_fonts import FontEmbedding, ligatures_change
    from pptx_text_metrics import TextWidthCalibration
    from text_effects import font_decoration_metrics
    from editor_document import apply_drafts, edit_svg, load_scenes, read_drafts, verified_flow_lines, text_slots, text_blocks, svg_root

NS = {"p": "http://schemas.openxmlformats.org/presentationml/2006/main",
      "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
      "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
      "mc": "http://schemas.openxmlformats.org/markup-compatibility/2006",
      "a14": "http://schemas.microsoft.com/office/drawing/2010/main",
      "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
      "ct": "http://schemas.openxmlformats.org/package/2006/content-types"}
for prefix in ("p", "a", "r"):
    ET.register_namespace(prefix, NS[prefix])
EMU = 9525  # CSS pixels at 96 dpi.
IDENTITY = (1, 0, 0, 1, 0, 0)
# 圆弧文字压扁弯弧的椭圆参数角（度），越大文本框越紧、弧两端越陡；按用户在 Mac PowerPoint 的判读设定。
ARC_FLATTEN_DEG = 60
# 文字零偏移发光：用户 2026-11-25 Mac 判读，按图形高斯拟合换算偏小，改用更大半径与强度。
TEXT_GLOW_RADIUS, TEXT_GLOW_ALPHA = 2.5, .55
# 字下描边改为字身后的同色外发光（用户 2026-11-26 Mac 判读：轮廓线压在字身上使字身变细）：
# 发光半径 = 描边露在字外的宽度 × TEXT_STROKE_GLOW；此时零偏移光晕改为零距离柔和阴影，模糊半径 = σ × TEXT_HALO_BLUR，
# 不透明度 = 源不透明度 × TEXT_HALO_ALPHA（不超过 1）。白色发光 2.5 倍经第七轮、光晕模糊 6σ 经第八轮判读确认。
TEXT_STROKE_GLOW, TEXT_HALO_BLUR, TEXT_HALO_ALPHA = 2.5, 6, 1.0
# 只对细描边使用外发光（露在字外的宽度不超过此值，像素）；粗描边用发光会变成一圈晕，仍用减半线宽的轮廓线。
TEXT_STROKE_GLOW_MAX_PX = 1.5
NUMBER = r"[-+]?(?:\d*\.\d+|\d+\.?\d*)(?:[eE][-+]?\d+)?"


class PptxExportError(ValueError):
    """Keep the failing layer address while preserving the original diagnostic."""
    def __init__(self, slide, scene, layer, cause):
        self.context = {'slide':slide, 'dataset':scene['dataset'], 'sample_id':scene['sample_id'],
                        'layer_id':layer['boxId'], 'layer_label':layer.get('label') or layer['boxId']}
        self.status = 422 if isinstance(cause, (ValueError, KeyError, FileNotFoundError, ET.ParseError)) else 500
        self.message = f'第 {slide} 页「{self.context["layer_label"]}」导出失败，' + (
            '请检查该图层的素材或样式后重试。' if self.status == 422 else '请重试；若仍失败，请反馈此图层。')
        super().__init__(f'{self.message} ({cause})')

    def payload(self):
        return {'code':'PPTX_LAYER_EXPORT_FAILED', 'error':self.message, 'context':self.context}


def effect_definitions(root):
    """读取 text_svg 规范形式的阴影滤镜与线性渐变；其他 defs 内容不在此解释。"""
    filters, gradients, patterns = {}, {}, {}
    for element in root.iter():
        tag = element.tag.split('}')[-1]
        if tag == 'filter':
            shadow = next((child for child in element if child.tag.split('}')[-1] == 'feDropShadow'), None)
            if shadow is not None:
                filters[element.get('id')] = {
                    'dx': float(shadow.get('dx', 2)), 'dy': float(shadow.get('dy', 2)),
                    'std': float(shadow.get('stdDeviation', 2)), 'color': shadow.get('flood-color', '#000000'),
                    'opacity': float(shadow.get('flood-opacity', 1)),
                    'count': sum(child.tag.split('}')[-1] == 'feDropShadow' for child in element)}
            elif element.find('{*}feMerge') is not None:
                lights = graphic_filter(element)['branches']
                filters[element.get('id')] = {'count':2,'lights':lights}
        elif tag == 'pattern':
            patterns[element.get('id')] = element
        elif tag in ('linearGradient','radialGradient'):
            gradients[element.get('id')] = {
                'type':tag,
                **({k:float(element.get(k,0)) for k in ('cx','cy','r')} if tag=='radialGradient' else {}),
                'x1': float(element.get('x1', 0)), 'y1': float(element.get('y1', 0)),
                'x2': float(element.get('x2', 1)), 'y2': float(element.get('y2', 0)),
                'stops': [(float(stop.get('offset', 0)), stop.get('stop-color', '#000000'), float(stop.get('stop-opacity', 1)))
                          for stop in element if stop.tag.split('}')[-1] == 'stop']}
    return {'filters': filters, 'gradients': gradients, 'patterns': patterns}


def reference(value):
    match = re.fullmatch(r'\s*url\(#([^)]+)\)\s*', value or '')
    return match.group(1) if match else None


def object_counts(group):
    # Office 使用 Choice 中的原生对象；兼容预览不应再计成一个可见图片图层。
    def visible(node):
        if node.tag == '{'+NS['mc']+'}AlternateContent':
            choice=node.find('mc:Choice',NS)
            selected=choice if choice is not None else node.find('mc:Fallback',NS)
            if selected is not None: yield from visible(selected)
            return
        yield node
        for child in node: yield from visible(child)
    elements=list(visible(group))
    shapes=[n for n in elements if n.tag=='{'+NS['p']+'}sp']
    textboxes=sum(shape.find('p:txBody',NS) is not None for shape in shapes)
    # 场景用图片图案填充的形状仍计为形状，另计数量，避免报告低估图片内容。
    filled=sum(shape.find('p:spPr/a:blipFill',NS) is not None for shape in shapes)
    return {'textboxes':textboxes,'shapes':len(shapes)-textboxes,'images':sum(n.tag=='{'+NS['p']+'}pic' for n in elements),
            'imageFilledShapes':filled}


def node(tag, parent=None, **attrs):
    prefix, name = tag.split(":")
    element = ET.Element(f"{{{NS[prefix]}}}{name}", {k: str(v) for k, v in attrs.items()})
    if parent is not None:
        parent.append(element)
    return element


def xml(element):
    for prefix in ("ct", "rel"):
        if element.tag.startswith("{"+NS[prefix]+"}"):
            ET.register_namespace("", NS[prefix])
    return ET.tostring(element, encoding="utf-8", xml_declaration=True)


def emu(value):
    return round(value * EMU)


def text_paint_ink(face, text, tracking):
    mask, offset = face.font_variant(size=face.size*4).getmask2(text, anchor='ls')
    bounds = mask.getbbox()
    if bounds:
        return ((bounds[0]+offset[0])/4, (bounds[1]+offset[1])/4,
                (bounds[2]+offset[0])/4+tracking*max(0,len(TEXT_UNITS.findall(text))-1), (bounds[3]+offset[1])/4)


def wordart_eligible(run):
    return (run['font_data'] is not None and not run.get('emoji')
            and run['style'].get('text-decoration','none') in ('none','')
            and run['text'].strip() == run['text'] and '\n' not in run['text'])


def asset(root, name):
    result = (root / name).resolve()
    if not result.is_relative_to(root.resolve()):
        raise ValueError(f"PPTX asset escapes run directory: {name}")
    return result


def multiply(left, right):
    a, b, c, d, e, f = left
    g, h, i, j, k, l = right
    return (a*g+c*h, b*g+d*h, a*i+c*j, b*i+d*j, a*k+c*l+e, b*k+d*l+f)


def point(matrix, p):
    a, b, c, d, e, f = matrix
    return (a*p[0]+c*p[1]+e, b*p[0]+d*p[1]+f)


def transform(value):
    result = IDENTITY
    tail = value or ""
    for match in re.finditer(r"(matrix|translate|scale|rotate)\s*\(([^)]*)\)", tail):
        name, raw = match.groups()
        numbers = list(map(float, re.findall(NUMBER, raw)))
        if name == "matrix" and len(numbers) == 6:
            current = tuple(numbers)
        elif name == "translate" and len(numbers) in (1, 2):
            current = (1, 0, 0, 1, numbers[0], numbers[1] if len(numbers) == 2 else 0)
        elif name == "scale" and len(numbers) in (1, 2):
            current = (numbers[0], 0, 0, numbers[-1], 0, 0)
        elif name == "rotate" and len(numbers) in (1, 3):
            angle = math.radians(numbers[0]); c, s = math.cos(angle), math.sin(angle)
            cx, cy = numbers[1:] if len(numbers) == 3 else (0, 0)
            current = (c, s, -s, c, cx-c*cx+s*cy, cy-s*cx-c*cy)
        else:
            raise ValueError(f"Unsupported SVG transform: {match.group(0)}")
        result = multiply(result, current)
    if re.sub(r"(matrix|translate|scale|rotate)\s*\([^)]*\)", "", tail).strip():
        raise ValueError(f"Unsupported SVG transform: {tail}")
    return result


def svg_style(element, inherited=None):
    style = {**(inherited or {}), **element.attrib}
    for item in element.get("style", "").split(";"):
        if ":" in item:
            key, value = item.split(":", 1); style[key.strip()] = value.strip()
    return style


def svg_nodes(element, inherited=None, matrix=IDENTITY):
    style = svg_style(element, inherited)
    matrix = multiply(matrix, transform(element.get("transform")))
    tag = element.tag.split("}")[-1]
    if tag in ("svg", "g"):
        for child in element:
            yield from svg_nodes(child, style, matrix)
    elif tag not in ("style", "defs", "title", "desc"):
        yield element, style, matrix


def svg_paths(element):
    """The bounded geometry compiler emits these primitives and M/L/Q/C/A/Z."""
    tag = element.tag.split("}")[-1]; a = element.attrib
    n = lambda key, default=0: float(a.get(key, default))
    if tag == "path":
        data = a["d"]
    elif tag == "line":
        data = f'M {n("x1")} {n("y1")} L {n("x2")} {n("y2")}'
    elif tag in ("polyline", "polygon"):
        coordinates = re.findall(NUMBER, a["points"])
        data = "M " + " ".join(coordinates[:2]) + " L " + " ".join(coordinates[2:])
        if tag == "polygon": data += " Z"
    elif tag in ("circle", "ellipse"):
        cx, cy = n("cx"), n("cy"); rx, ry = (n("r"), n("r")) if tag == "circle" else (n("rx"), n("ry"))
        data = f"M {cx-rx} {cy} A {rx} {ry} 0 1 0 {cx+rx} {cy} A {rx} {ry} 0 1 0 {cx-rx} {cy} Z"
    elif tag == "rect":
        x, y, w, h = n("x"), n("y"), n("width"), n("height")
        rx, ry = min(n("rx", n("ry")), w/2), min(n("ry", n("rx")), h/2)
        if not rx or not ry:
            data = f"M {x} {y} L {x+w} {y} {x+w} {y+h} {x} {y+h} Z"
        else:
            data = (f"M {x+rx} {y} L {x+w-rx} {y} A {rx} {ry} 0 0 1 {x+w} {y+ry} "
                    f"L {x+w} {y+h-ry} A {rx} {ry} 0 0 1 {x+w-rx} {y+h} "
                    f"L {x+rx} {y+h} A {rx} {ry} 0 0 1 {x} {y+h-ry} "
                    f"L {x} {y+ry} A {rx} {ry} 0 0 1 {x+rx} {y} Z")
    else:
        raise ValueError(f"Unsupported editable SVG element: {tag}")
    pen = RecordingPen(); parse_path(data, pen)
    return pen.value


def color(parent, value, opacity=1):
    if value == "none":
        node("a:noFill", parent); return
    # Generated geometry uses hex; plain names also support legacy text scenes.
    from PIL import ImageColor
    rgb = ImageColor.getrgb(value)[:3]
    fill = node("a:solidFill", parent)
    rgb_node = node("a:srgbClr", fill, val="".join(f"{v:02X}" for v in rgb))
    if opacity < 1:
        node("a:alpha", rgb_node, val=round(max(0, opacity)*100000))


def path_xml(parent, operations, matrix, width, height, fill="norm", stroke=True):
    path = node("a:path", parent, w=max(1, emu(width)), h=max(1, emu(height)), fill=fill, stroke=int(stroke))
    for operation, points in operations:
        if operation == "endPath": continue
        name = {"moveTo": "moveTo", "lineTo": "lnTo", "curveTo": "cubicBezTo", "qCurveTo": "quadBezTo", "closePath": "close"}[operation]
        segment = node("a:"+name, path)
        for p in points:
            x, y = point(matrix, p)
            node("a:pt", segment, x=emu(x), y=emu(y))


def clip_polygon(points, width, height):
    """Clip filled outlines; introduced viewport edges carry no stroke."""
    for axis, bound, greater in ((0, 0, True), (0, width, False), (1, 0, True), (1, height, False)):
        output = []
        if not points: return []
        previous = points[-1]; previous_inside = (previous[axis] >= bound if greater else previous[axis] <= bound)
        for current in points:
            inside = current[axis] >= bound if greater else current[axis] <= bound
            if inside != previous_inside:
                ratio = (bound-previous[axis])/(current[axis]-previous[axis])
                output.append(tuple(previous[i]+ratio*(current[i]-previous[i]) for i in (0, 1)))
            if inside: output.append(current)
            previous, previous_inside = current, inside
        points = output
    return points


def flattened(operations, matrix):
    paths = []; current = []; start = None
    for op, points in operations:
        p = [point(matrix, value) for value in points]
        if op == "moveTo":
            if current: paths.append((current, False))
            current = [p[0]]; start = p[0]
        elif op == "lineTo": current.extend(p)
        elif op in ("qCurveTo", "curveTo"):
            origin = current[-1]
            # Subpixel flattening only for paths that require viewport clipping.
            length = sum(math.dist(a, b) for a, b in zip([origin]+p, p))
            steps = min(4096, max(8, math.ceil(length/1.5)))
            for i in range(1, steps+1):
                t = i/steps; u = 1-t
                weights = [u*u, 2*u*t, t*t] if len(p) == 2 else [u**3, 3*u*u*t, 3*u*t*t, t**3]
                current.append(tuple(sum(w*v[axis] for w, v in zip(weights, [origin]+p)) for axis in (0, 1)))
        elif op == "closePath":
            if current[-1] != start: current.append(start)
            paths.append((current, True)); current = []
        elif op == "endPath":
            if current: paths.append((current, False)); current = []
    if current: paths.append((current, False))
    return paths


def polygon_ops(points):
    return [("moveTo", [points[0]])]+[("lineTo", [p]) for p in points[1:]]+[("closePath", [])]


def export_issues(report, scenes):
    """Describe conversion differences in the exported file, without diagnostics UI."""
    translations = {
        'Text bounds reach the SVG viewport; native PowerPoint text may reveal clipped glyph edges': '文字接近图层边缘，请检查是否出现多余或被裁切的字形。',
        'PowerPoint text maps font weight to regular/bold; check intermediate or variable font weights': '字重会转换为常规或加粗，请检查文字粗细。',
        'SVG variable font axes require visual review in PowerPoint': '字体的可变样式可能有差异，请检查文字外观。',
        'SVG font features require visual review in PowerPoint': '部分字体特性可能有差异，请检查文字外观。',
        'Nonuniform text scaling needs visual review in PowerPoint': '文字经过非等比缩放，请检查文字比例。',
        'Overlapping SVG spans share one textbox; check native character positions': '部分文字相互重叠，请检查字符间距。',
        'Overlapping SVG text lines share one textbox; check native paragraph spacing': '部分文字行相互重叠，请检查段落间距。',
        'Independent SVG text transforms merged into one editable layer textbox; check rotation and layout': '文字已合并为可编辑文本框，请检查旋转和排版。',
        'Skewed SVG text retains editable content and rotation; PowerPoint cannot preserve text shear exactly': '文字的倾斜效果可能有差异，请检查外观。',
        'Combined SVG fill/stroke opacity may differ where they overlap in PowerPoint': '填充和描边的重叠处可能有透明度差异。',
        'Clipped translucent stroke outlines can overlap; check opacity in PowerPoint': '半透明描边可能相互重叠，请检查边缘透明度。',
        'Opaque stroke-below WordArt uses half-width native outline; inner and outer edges remain approximate': '文字描边已按可见粗细减半映射，内外边界仍有近似差异。',
        'SVG dash phase or even-odd fill requires visual review in PowerPoint': '虚线或填充效果可能有差异，请检查形状外观。',
        'Viewport-clipped geometry uses editable polygon outlines (curves approximated within subpixel sampling)': '曲线边缘已转换为可编辑轮廓，请检查形状边缘。',
        'Radial gradient approximated by grouped editable vector bands; gradient stop editing is not retained': '径向渐变已转换为可编辑矢量组，可整体移动和缩放；颜色分布有近似，不能作为单个渐变调整。',
        'Source scene is incomplete; only successfully reconstructed layers are exported': '原图的部分图层未生成，文件只包含已完成的图层。',
        'SVG shadow/glow preserved as a static image with editable native body; editing body geometry or opacity does not recompute the shadow': '阴影或发光是静态图片，修改主体形状或透明度后阴影不会跟随。',
        'SVG shadow/glow exported as an editable native shadow; blur appearance can vary between clients': '阴影或发光已转为原生效果，不同软件的模糊程度可能不同。',
        'SVG shadow was cut by a clip or the layer bounds; the native PowerPoint shadow is drawn in full': '原图层把阴影截在了边界或裁切处，PPTX 中的原生阴影是完整的，边缘处可能比原图层多出一些。',
        'Text shadow blur is mapped approximately to PowerPoint; verify it in the target client': '文字阴影的模糊程度为近似换算，请检查阴影外观。',
        'Text glow is mapped approximately to PowerPoint; verify it in the target client': '文字发光的范围为近似换算，请检查发光外观。',
        'Text outline below the fill is drawn as a glow behind the text; adjust it under Text Effects > Glow': '字下的描边以字身后的发光表示，可在“文本效果 > 发光”中调整。',
        'Curved text uses a PowerPoint arch WordArt fitted to the source path; check the arc and letter spacing': '沿弧排列的文字已转为艺术字弯曲，可直接改字；弧度按原路径拟合，请检查字距。',
        'Only the first text shadow is exported to PowerPoint': '文字有多层阴影，PPTX 只保留第一层。',
        'Native Office Math uses Cambria Math; SVG glyph layout and fitted glow remain approximate': '公式已转为原生公式，字体为 Cambria Math，字形与发光为近似。',
        'Same-color opaque source shapes merged into one editable path before group effects; individual source shapes and stroke widths are not retained': '同色形状已合并为一条路径，不能再单独选中原来的各个形状。',
        'Group opacity applied to non-overlapping shapes; moving them to overlap may change transparency': '组透明度已分配到各形状，移动后若相互重叠，透明度会与原图不同。',
        'Text outline is drawn above the fill in PowerPoint; SVG places it below, so thin strokes look heavier': '文字描边在 PowerPoint 中画在填充上方，文字会略显粗。',
        'Text gradient range follows the PowerPoint text box, not the SVG glyph box; check the colour span': '文字渐变按文本框范围铺开，颜色分布可能与原图不同。',
        'Official source font retained; SVG shear/horizontal glyph scaling is not baked into a custom font. Native textbox placement and rotation remain editable; glyph shape may differ.': '文字的斜切或横向缩放没有保留，字形会比原图正、窄或宽。',
        'Official font layout tables are retained; disabled SVG ligatures require visual review in PowerPoint/WPS.': '原图关闭了连字，PowerPoint 可能把其中的字母连写。',
        'Color emoji retained as native editable text; verify color font support in your PowerPoint or WPS version': '彩色 emoji 依赖客户端的彩色字体支持，可能显示为黑白。',
    }
    labels = {(scene['dataset'], scene['sample_id']): {layer['boxId']: layer.get('label') or layer['boxId'] for layer in scene['layers']} for scene in scenes}
    issues = []
    seen = set()
    for slide_index, slide in enumerate(report['slides'], 1):
        names = labels.get((slide['dataset'], slide['sample_id']), {})
        for warning in slide['warnings']:
            message = warning['message']
            text = translations.get(message)
            if '纹理文本' in message:
                text = message
            if message.startswith('SVG part '):
                text = '此图层包含为保留效果而使用的图片部件，具体范围见导出报告。'
            if message.startswith('Mixed or decorated text retains native run paint'):
                text = '混合样式文字仍可编辑，但 LibreOffice 可能简化其中的渐变或描边。'
            if message.startswith('Font files differ for '):
                text = '同名字体来自不同文件，已统一嵌入其中一份，字形可能有细微差别。'
            if message.startswith('Font not embedded:'):
                text = '字体未能嵌入，请查看字体报告并在编辑设备安装对应字体。'
            if message.startswith('Content ') and ' uses a PNG in PPTX: ' in message:
                text = '部分文字为保留字效转成了图片，不能直接改字。'
            if message.startswith('Content ') and 'follows a curved baseline' in message:
                text = '沿曲线排列的文字已转为轮廓，可整体移动缩放，但不能直接改字。'
            if message.startswith('Font ') and ' does not permit editable embedding (' in message and 'native text uses embeddable ' in message:
                original = message[len('Font '):message.index(' does not permit')]
                text = f'字体 {original} 的许可不允许嵌入 PPTX，已换成可嵌入的相近字体 {message.rsplit("embeddable ", 1)[1].removesuffix(" instead")}，字形与原图略有不同。'
            if message.startswith('Font weight ') and ' requested; PowerPoint face has weight ' in message:
                text = '字重已映射到常规或粗体，粗细与原图不同。' + ('原字体没有粗体，加粗由软件模拟。' if 'synthesized bold' in message else '')
            if text is None:
                # 未单独翻译的提示保留原文，写明具体风险，不用笼统的“请检查”。
                text = '字体度量信息不完整，请安装相同字体并检查文字间距。' if message.startswith('Font metrics unavailable for ') else '转换近似：' + message
            label = names.get(warning['layer'], warning['layer'])
            note = f'第 {slide_index} 页' + (f' · {label}' if label else '') + '：' + text
            identity = (slide_index, warning['layer'], note)
            if identity not in seen:
                seen.add(identity)
                issues.append({'slide':slide_index, 'dataset':slide['dataset'], 'sample_id':slide['sample_id'],
                               'layer_id':warning['layer'], 'layer_label':label, 'message':note})
    return issues


class Slide:
    def __init__(self, run, scene, width, height, media, embedded_fonts=None, slide_number=1, texture_text='native'):
        self.embedded_fonts = embedded_fonts if embedded_fonts is not None else FontEmbedding()
        self.run, self.scene, self.media = run, scene, media
        self.texture_text = texture_text
        self.slide_number = slide_number
        self.width, self.height = width, height
        canvas = scene["canvas"]
        self.scale = min(width/canvas["width"], height/canvas["height"])
        self.offset = ((width-canvas["width"]*self.scale)/2, (height-canvas["height"]*self.scale)/2)
        self.root = node("p:sld")
        common = node("p:cSld", self.root, name=str(scene["sample_id"]))
        self.tree = node("p:spTree", common)
        nv = node("p:nvGrpSpPr", self.tree); node("p:cNvPr", nv, id=1, name=""); node("p:cNvGrpSpPr", nv); node("p:nvPr", nv)
        node("p:grpSpPr", self.tree)
        self.rels = node("rel:Relationships")
        self.relationship("slideLayout", "/ppt/slideLayouts/slideLayout6.xml")
        self.next_id = 2; self.warnings = []; self.fonts = set(); self.layers = []
        self.text_width_calibration = TextWidthCalibration()

    def warn(self, layer, message):
        record = {"layer": layer["boxId"], "message": message}
        if record not in self.warnings: self.warnings.append(record)

    def relationship(self, kind, target):
        identifier = "rId"+str(len(self.rels)+1)
        node("rel:Relationship", self.rels, Id=identifier, Type=NS["r"]+"/"+kind, Target=target)
        return identifier

    def identity(self, parent, name, kind="sp", textbox=False):
        nv = node("p:nv"+kind[0].upper()+kind[1:]+"Pr", parent)
        node("p:cNvPr", nv, id=self.next_id, name=name); self.next_id += 1
        node("p:cNv"+kind[0].upper()+kind[1:]+"Pr", nv, **({"txBox": 1} if textbox else {}))
        node("p:nvPr", nv)

    def xfrm(self, parent, x, y, width, height, **attributes):
        tr = node("a:xfrm", parent, **attributes)
        node("a:off", tr, x=emu(x), y=emu(y)); node("a:ext", tr, cx=max(1, emu(width)), cy=max(1, emu(height)))
        return tr

    def group(self, layer):
        group = node("p:grpSp", self.tree)
        self.identity(group, f'{layer["boxId"]}: {layer.get("label", "")}', "grpSp")
        prop = node("p:grpSpPr", group)
        placement = layer.get("placement") or layer["crop"]; crop = layer["crop"]
        x, y = placement["x"]*self.scale+self.offset[0], placement["y"]*self.scale+self.offset[1]
        size = layer.get('editor') or {**crop, **placement}
        tr = self.xfrm(prop, x, y, size["width"]*self.scale, size["height"]*self.scale)
        node("a:chOff", tr, x=0, y=0); node("a:chExt", tr, cx=emu(crop["width"]), cy=emu(crop["height"]))
        return group

    def media_relationship(self, data):
        if not data.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("Layer images must be PNG")
        digest = hashlib.sha256(data).digest()
        if digest not in self.media:
            self.media[digest] = (f"image{len(self.media)+1}.png", data)
        name = self.media[digest][0]
        target = "../media/"+name
        for rel in self.rels:
            if rel.get('Target') == target:
                return rel.get('Id')
        return self.relationship("image", target)

    def pattern_fill(self, layer, pattern, opacity, scale=(1,1), offset=(0,0), text_fallback=False, material_context=None):
        image = pattern.find('{*}image')
        if image is None or len(pattern) != 1 or pattern.get('patternUnits') != 'userSpaceOnUse':
            raise ValueError('Unsupported SVG pattern tile')
        data = read_tile(asset(self.run, layer['svg']).parent, image.get('href', ''))
        mapped = pattern.get('data-material') == 'masked-texture-v1'
        if mapped and material_context is not None:
            matrix, frame = material_context
            m = multiply(matrix, transform(pattern.get('patternTransform')))
            if abs(m[1])+abs(m[2])>1e-5 or min(m[0],m[3])<=0:
                raise ValueError('Unsupported native material mapping')
            scale = (m[0],m[3])
            offset = ((m[4]-frame[0]) % (float(pattern.get('width'))*scale[0]),
                      (m[5]-frame[1]) % (float(pattern.get('height'))*scale[1]))
        fill = node('a:blipFill', rotWithShape=0 if mapped else 1, **({'dpi':96} if mapped else {}))
        blip = node('a:blip', fill, **{f'{{{NS["r"]}}}embed': self.media_relationship(data)})
        if opacity < 1:
            node('a:alphaModFix', blip, amt=round(opacity*100000))
        node('a:tile', fill, sx=round(scale[0]*100000), sy=round(scale[1]*100000),
             tx=emu(offset[0]), ty=emu(offset[1]), algn='tl')
        if text_fallback:
            # 保留原尺寸墨纹，在无法显示文字位图填充的客户端使用图块的平均色与透明度。
            extension = node('a:ext', node('a:extLst', blip), uri='{28A0092B-C50C-407E-A947-70E740481C1C}')
            node('a14:useLocalDpi', extension, val=0)
            alternate = node('mc:AlternateContent')
            node('mc:Choice', alternate, Requires='a14').append(fill)
            with Image.open(io.BytesIO(data)) as tile:
                red, green, blue, alpha = tile.convert('RGBA').resize((1, 1), Image.Resampling.BOX).getpixel((0, 0))
            color(node('mc:Fallback', alternate), f'#{red:02x}{green:02x}{blue:02x}', opacity*alpha/255)
            return alternate
        return fill

    def image(self, group, layer, data=None, bounds=None, label=None):
        if data is None: data = asset(self.run, layer["image"]).read_bytes()
        rid = self.media_relationship(data)
        picture = node("p:pic", group); self.identity(picture, label or layer["boxId"]+" image", "pic")
        fill = node("p:blipFill", picture); blip = node("a:blip", fill, **{f'{{{NS["r"]}}}embed': rid})
        opacity = layer.get('editor', {}).get('opacity', 1)
        if opacity < 1:
            node('a:alphaModFix', blip, amt=round(opacity*100000))
        node("a:fillRect", node("a:stretch", fill))
        prop = node("p:spPr", picture); self.xfrm(prop, *(bounds or (0, 0, layer["crop"]["width"], layer["crop"]["height"])))
        node("a:avLst", node("a:prstGeom", prop, prst="rect"))

    def shape(self, group, layer, operations, matrix, style, suffix=""):
        shape = node("p:sp", group); self.identity(shape, layer["boxId"]+" geometry"+suffix)
        prop = node("p:spPr", shape); crop = layer["crop"]
        self.xfrm(prop, 0, 0, crop["width"], crop["height"])
        geometry = node("a:custGeom", prop)
        for name in ("avLst", "gdLst", "ahLst", "cxnLst"): node("a:"+name, geometry)
        node("a:rect", geometry, l=0, t=0, r="r", b="b")
        path_xml(node("a:pathLst", geometry), operations, matrix, crop["width"], crop["height"])
        opacity = float(style.get("opacity", 1))
        color(prop, style.get("fill", "black"), opacity*float(style.get("fill-opacity", 1)))
        stroke = style.get("stroke", "none"); stroke_width = float(style.get("stroke-width", 1))
        # 线宽不随图层组合缩放，按组合缩放换算（与图形导出一致）。
        size = layer.get('editor') or {**crop, **(layer.get('placement') or {})}
        line = node("a:ln", prop, w=max(1, emu(stroke_width*self.scale*size['width']/crop['width'])), cap={"butt": "flat", "round": "rnd", "square": "sq"}.get(style.get("stroke-linecap", "butt"), "flat"))
        # A zero width removes the stroke, including legacy dash metadata.
        # Do not normalize dash lengths or create hairlines for disabled strokes.
        if stroke == 'none' or stroke_width <= 0:
            node('a:noFill', line)
            return
        color(line, stroke, opacity*float(style.get("stroke-opacity", 1)))
        dash = list(map(float, re.findall(NUMBER, style.get("stroke-dasharray", ""))))
        if dash:
            custom = node("a:custDash", line)
            for i in range(0, len(dash), 2):
                node("a:ds", custom, d=round(dash[i]/stroke_width*100000), sp=round(dash[i+1]/stroke_width*100000))
        join = style.get("stroke-linejoin", "miter")
        node("a:"+join, line, **({"lim": round(float(style.get("stroke-miterlimit", 4))*100000)} if join == "miter" else {}))

    def geometry(self, group, layer, element, style, matrix):
        if float(style.get('stroke-width', 1)) <= 0:
            style = {**style, 'stroke':'none'}
        operations = svg_paths(element)
        width, height = layer["crop"]["width"], layer["crop"]["height"]
        outlines = flattened(operations, matrix)
        margin = float(style.get("stroke-width", 1))/2 if style.get("stroke", "none") != "none" else 0
        # Bézier control points can lie outside while the actual curve stays inside.
        clipped = any(x-margin < -.01 or y-margin < -.01 or x+margin > width+.01 or y+margin > height+.01
                      for points, _ in outlines for x, y in points)
        dash_offset = float(style.get("stroke-dashoffset", 0)) if style.get('stroke', 'none') != 'none' else 0
        evenodd = style.get("fill-rule") == "evenodd"
        if float(style.get("opacity", 1)) < 1 and style.get("fill", "black") != "none" and style.get("stroke", "none") != "none":
            self.warn(layer, "Combined SVG fill/stroke opacity may differ where they overlap in PowerPoint")
        if not clipped and not dash_offset and not evenodd:
            self.shape(group, layer, operations, matrix, style); return
        # Preserve editability for unsupported native stroke/fill semantics while
        # explicitly flagging the visual difference. Never substitute a bitmap.
        if dash_offset or evenodd:
            self.warn(layer, "SVG dash phase or even-odd fill requires visual review in PowerPoint")
        if not clipped:
            self.shape(group, layer, operations, matrix, style); return
        if any(op in ("curveTo", "qCurveTo") for op, _ in operations):
            self.warn(layer, "Viewport-clipped geometry uses editable polygon outlines (curves approximated within subpixel sampling)")
        if style.get("stroke", "none") != "none" and float(style.get("opacity", 1))*float(style.get("stroke-opacity", 1)) < 1:
            self.warn(layer, "Clipped translucent stroke outlines can overlap; check opacity in PowerPoint")
        fill = style.get("fill", "black")
        if fill != "none":
            for points, _ in outlines:
                polygon = clip_polygon(points, width, height)
                if len(polygon) >= 3:
                    self.shape(group, layer, polygon_ops(polygon), IDENTITY, {**style, "stroke": "none"}, " fill")
        if style.get("stroke", "none") != "none":
            self.clipped_stroke(group, layer, outlines, style, width, height)

    def clipped_stroke(self, group, layer, outlines, style, width, height):
        """Outline stroke pieces so viewport edges never acquire new strokes."""
        radius = float(style.get("stroke-width", 1))/2
        fill_style = {**style, "fill": style["stroke"], "fill-opacity": style.get("stroke-opacity", 1), "stroke": "none"}
        dash = list(map(float, re.findall(NUMBER, style.get("stroke-dasharray", ""))))
        cap, join = style.get("stroke-linecap", "butt"), style.get("stroke-linejoin", "miter")
        def emit(points):
            polygon = clip_polygon(points, width, height)
            if len(polygon) >= 3: self.shape(group, layer, polygon_ops(polygon), IDENTITY, fill_style, " stroke")
        def disk(center):
            count = max(16, min(128, math.ceil(radius*8)))
            emit([(center[0]+radius*math.cos(i*2*math.pi/count), center[1]+radius*math.sin(i*2*math.pi/count)) for i in range(count)])
        for points, closed in outlines:
            cursor = -float(style.get("stroke-dashoffset", 0))
            for i, (start, end) in enumerate(zip(points, points[1:])):
                length = math.dist(start, end)
                if length < 1e-9: continue
                ux, uy = (end[0]-start[0])/length, (end[1]-start[1])/length
                ranges = [(0, length)]
                if dash:
                    ranges = []; period = sum(dash); offset = 0
                    for j in range(0, len(dash), 2):
                        first = math.floor((cursor-offset-dash[j])/period)
                        last = math.ceil((cursor+length-offset)/period)
                        for repeat in range(first, last+1):
                            a, b = offset+repeat*period-cursor, offset+dash[j]+repeat*period-cursor
                            if b >= 0 and a <= length: ranges.append((max(0, a), min(length, b)))
                        offset += dash[j]+dash[j+1]
                for a, b in ranges:
                    p = (start[0]+ux*a, start[1]+uy*a); q = (start[0]+ux*b, start[1]+uy*b)
                    begin_cap, end_cap = bool(dash) or (i == 0 and not closed), bool(dash) or (i == len(points)-2 and not closed)
                    if cap == "square":
                        if begin_cap: p = (p[0]-ux*radius, p[1]-uy*radius)
                        if end_cap: q = (q[0]+ux*radius, q[1]+uy*radius)
                    dx, dy = -uy*radius, ux*radius
                    emit([(p[0]+dx,p[1]+dy),(q[0]+dx,q[1]+dy),(q[0]-dx,q[1]-dy),(p[0]-dx,p[1]-dy)])
                    if cap == "round":
                        if begin_cap: disk(p)
                        if end_cap: disk(q)
                if not dash and (i > 0 or closed):
                    previous = points[i-1] if i else points[-2]
                    previous_length = math.dist(previous, start)
                    if previous_length > 1e-9:
                        vx, vy = (start[0]-previous[0])/previous_length, (start[1]-previous[1])/previous_length
                        if join == "round": disk(start)
                        else:
                            for side in (-1, 1):
                                p = (start[0]-vy*radius*side,start[1]+vx*radius*side)
                                q = (start[0]-uy*radius*side,start[1]+ux*radius*side)
                                cross = vx*uy-vy*ux; polygon = [p,start,q]
                                if join == "miter" and abs(cross) > 1e-9:
                                    t = ((q[0]-p[0])*uy-(q[1]-p[1])*ux)/cross
                                    tip = (p[0]+t*vx,p[1]+t*vy)
                                    if math.dist(start,tip) <= radius*float(style.get("stroke-miterlimit",4)): polygon = [p,tip,q]
                                emit(polygon)
                cursor += length

    def text(self, layer, element, inherited, matrix, fonts):
        """Read positioned SVG spans without turning style boundaries into shapes."""
        source_matrix = matrix
        horizontal_scale, shear = 1, 0
        a,b,c,d,e,f = matrix; sx = math.hypot(a,b); determinant = a*d-b*c
        if determinant > 1e-9 and sx > 1e-9:
            sy = determinant/sx
            horizontal_scale, shear = sx/sy, (a*c+b*d)/determinant
            if abs(horizontal_scale-1) < 1e-9: horizontal_scale = 1
            if abs(shear) < 1e-9: shear = 0
            if horizontal_scale != 1 or shear != 0:
                matrix = (a/sx*sy,b/sx*sy,-b/sx*sy,a/sx*sy,e,f)
        elif determinant < 0:
            self.warn(layer, 'Reflected SVG text requires visual review; editable text reflection is not preserved')
        x = float(element.get("x", 0)); baseline = float(element.get("y", 0))
        line_baseline = baseline
        pieces = []
        if element.text: pieces.append((element.text, inherited, None, None))
        for span in element:
            if span.tag.split("}")[-1] != "tspan": raise ValueError("Unsupported nested SVG text")
            pieces.append((span.text or "", svg_style(span, inherited), span.get("x"), span.get("y")))
            if span.tail: pieces.append((span.tail, inherited, None, None))
        spaced = []
        for content,style,xpos,ypos in pieces:
            spacing = style.get('word-spacing', 'normal')
            word = 0 if spacing == 'normal' else float(spacing.removesuffix('px'))
            if not word or not re.search(r'[ \u00a0]',content):
                spaced.append((content,style,xpos,ypos))
                continue
            for i,part in enumerate(re.findall(r'[ \u00a0]+|[^ \u00a0]+',content)):
                paint = style if part[0] not in ' \u00a0' else {**style,'letter-spacing':float(style.get('letter-spacing',0))+word}
                spaced.append((part,paint,xpos if i==0 else None,ypos if i==0 else None))
        pieces = spaced
        current = {"runs":[], "baseline":line_baseline, "matrix":matrix}
        positioned = [current]
        for content, style, explicit_x, explicit_y in pieces:
            if not content:
                if element.get('data-vertical-empty') != 'true':
                    continue
                content = ' '
            style = {**style, '_material_matrix': source_matrix, 'opacity': float(style.get('opacity', 1))*layer.get('editor', {}).get('opacity', 1)}
            if explicit_x is not None: x = float(explicit_x)
            if explicit_y is not None: baseline = float(explicit_y)
            # 同一横排行内的小字号、上移和下移属于富文本片段；只有显式换行另起段落。
            paragraph_baseline = (float(style.get('data-line-baseline', line_baseline))
                                  if element.get('data-text-block') == 'true' else baseline)
            if current['runs'] and (explicit_x is not None or explicit_y is not None):
                current = {'runs':[], 'baseline':paragraph_baseline, 'matrix':matrix}
                positioned.append(current)
            elif not current['runs']:
                current['baseline'] = paragraph_baseline
            unit_count = len(TEXT_UNITS.findall(content))
            font_size = float(style.get("font-size", 16))
            family = style.get("font-family", "Arial").strip("\"'")
            font = fonts.get(family)
            resolved = self.embedded_fonts.resolve(font[0] if font else family, font[1] if font else None,
                self.font_weight(style), style.get('font-style')=='italic', dict(self.font_axes(style)),
                horizontal_scale=horizontal_scale, shear=shear)
            family = resolved['family']
            for warning in resolved['warnings']:
                self.warn(layer, warning)
            emoji = style.get('data-emoji') == 'true'
            if emoji and font:
                _, ink, advance, (ascent, descent) = render_cluster(resolved['data'], content, font_size)
                source_advance = advance
                self.warn(layer, 'Color emoji retained as native editable text; verify color font support in your PowerPoint or WPS version')
            elif font:
                data = resolved['data']
                face = text_face(io.BytesIO(data), font_size, content)
                advance = face.getlength(content)
                source_advance = advance
                if horizontal_scale != 1:
                    base = self.embedded_fonts.resolve(font[0],font[1],self.font_weight(style),
                        style.get('font-style')=='italic',dict(self.font_axes(style)))
                    source_advance = text_face(io.BytesIO(base['data']), font_size, content).getlength(content)
                ascent, descent = face.getmetrics()
                ink = face.getbbox(content, anchor="ls")
            else:
                advance = unit_count*font_size*.65; ascent, descent = font_size*.8, font_size*.2
                source_advance = advance
                ink = (0, -ascent, advance, descent)
                self.warn(layer, f"Font metrics unavailable for {family}; install the original font and check text fit")
            tracking = float(style.get("letter-spacing", 0))
            native_tracking = 0 if emoji else tracking*horizontal_scale
            run_size = font_size
            if font and not emoji and resolved.get('substitutedFrom') and content:
                # 替换字体保持原字体的行宽：先调字距（每个间隔最多收紧 0.1 字号），仍偏宽时再按比例缩小字号；
                # 后续片段仍按原字体的前进量定位。
                source_advance = text_face(io.BytesIO(font[1]), font_size, content).getlength(content)
                gaps = max(0, unit_count-1)
                extra = max(-.1*font_size, (source_advance-advance)/gaps) if gaps else 0
                fitted = advance+extra*gaps
                ratio = min(1, source_advance/fitted) if fitted > 0 else 1
                native_tracking += extra
                if ratio < .98 and content.strip():
                    run_size, native_tracking = font_size*ratio, native_tracking*ratio
                    advance, ascent, descent = advance*ratio, ascent*ratio, descent*ratio
                    ink = tuple(v*ratio for v in ink)
            paint_ink = None
            if font and not emoji and (reference(style.get('fill')) or
                    (style.get('stroke','none') != 'none' and float(style.get('stroke-width',1)) > 0)):
                # 普通文本框保留原行框；艺术字按真实笔画范围定框，排除字体左右留白。
                paint_ink = text_paint_ink(face, content, native_tracking)
            current["runs"].append({"text":"" if element.get("data-vertical-empty") == "true" else content,"family":family,"size":run_size,"style":{**style,'letter-spacing':native_tracking},
                                   "x":x*horizontal_scale+shear*baseline,"baseline":baseline,"width":advance+native_tracking*max(0,unit_count-1),
                                   "font_data":resolved['data'],"font_face":resolved,"emoji":emoji,
                                   "advance":advance,"ascent":ascent,"descent":descent,
                                   "ink":(ink[0],ink[1],ink[2]+native_tracking*max(0,unit_count-1),ink[3]),
                                   "paintInk":paint_ink})
            x += source_advance+tracking*(1 if emoji else unit_count)
        return [line for line in positioned if line['runs']]

    def text_gradient(self, parent, name, opacity, sx, sy, bounds, layer):
        from PIL import ImageColor
        if __package__:
            from .pptx_graphics import linear_fill, native_stops
        else:
            from pptx_graphics import linear_fill, native_stops
        g = self.defs['gradients'].get(name)
        if g is None:
            raise ValueError(f'Text gradient is not defined: {name}')
        stops = [(t, (*ImageColor.getrgb(c)[:3], alpha*opacity)) for t,c,alpha in g['stops']]
        if g['type']=='linearGradient' and bounds:
            parent.append(linear_fill(stops,(g['x1'],g['y1']),(g['x2'],g['y2']),(sx,0,0,sy,0,0),bounds))
            return
        native = node('a:gradFill', parent, rotWithShape=1)
        native_stops(native, stops)
        if g['type']=='radialGradient':
            path = node('a:path', native, path='circle')
            node('a:fillToRect', path, l=50000,t=50000,r=50000,b=50000)
            if bounds:
                x,y,r,b = bounds
                cx,cy,rx,ry = g['cx']*sx,g['cy']*sy,g['r']*sx,g['r']*sy
                node('a:tileRect', native, l=round(100000*(cx-rx-x)/(r-x)),t=round(100000*(cy-ry-y)/(b-y)),
                     r=round(100000*(r-cx-rx)/(r-x)),b=round(100000*(b-cy-ry)/(b-y)))
            self.warn(layer,'径向文字渐变使用原生路径填充，渐变范围可能随客户端和改字后的文本框变化。')
        else:
            angle = math.degrees(math.atan2((g['y2']-g['y1'])*sy,(g['x2']-g['x1'])*sx)) % 360
            node('a:lin',native,ang=round(angle*60000),scaled=0)
            self.warn(layer,'Text gradient range follows the PowerPoint text box, not the SVG glyph box; check the colour span')

    def run_paint(self, rp, layer, style, sx, sy, include_shadow=True, paint_box=None, positioned_column=False, material_context=None):
        """按 a:rPr 的子元素顺序写出描边、填充与阴影；顺序为 ln → 填充 → effectLst。"""
        opacity = float(style.get('opacity', 1))
        fill, fill_opacity = style.get('fill', 'black'), opacity*float(style.get('fill-opacity', 1))
        name = reference(fill)
        stroke, width = style.get('stroke', 'none'), float(style.get('stroke-width', 1))
        if self.outer_stroke(style):
            self.warn(layer, 'Text outline below the fill is drawn as a glow behind the text; adjust it under Text Effects > Glow')
        elif stroke != 'none' and width > 0:
            stroke_opacity = opacity*float(style.get('stroke-opacity', 1))
            order = style.get('paint-order', 'normal').split()
            stroke_below = 'stroke' in order and ('fill' not in order or order.index('stroke') < order.index('fill'))
            # 不透明字面遮住源描边内半侧，PowerPoint 的轮廓线压在字面上；线宽取一半，使可见粗细一致（用户 2026-11-25 Mac 判读白边过粗）。
            half_outline = (stroke_below and fill != 'none' and name is None
                            and fill_opacity == 1 and stroke_opacity == 1)
            if half_outline:
                width /= 2
            line = node('a:ln', rp, w=max(1, emu(width*sx)))
            if reference(stroke):
                self.text_gradient(line, reference(stroke), stroke_opacity, sx, sy, paint_box, layer)
            else:
                color(line, stroke, stroke_opacity)
            node('a:round', line)
            if half_outline:
                self.warn(layer, 'Opaque stroke-below WordArt uses half-width native outline; inner and outer edges remain approximate')
            elif stroke_below:
                self.warn(layer, 'Text outline is drawn above the fill in PowerPoint; SVG places it below, so thin strokes look heavier')
        if name in self.defs.get('patterns', {}):
            rp.append(self.pattern_fill(layer, self.defs['patterns'][name], fill_opacity, (sx,sy), text_fallback=positioned_column,material_context=material_context))
            self.warn(layer, '原生书法列可改字。兼容客户端显示墨纹代表色，另存后可能仅保留此颜色。' if positioned_column else
                      '原生纹理文本可改字。LibreOffice 25.8 会显示为黑色，另存后可能移除墨纹。')
        elif name:
            self.text_gradient(rp, name, fill_opacity, sx, sy, paint_box, layer)
        elif fill_opacity <= 0:
            node('a:noFill', rp)
        else:
            color(rp, fill, fill_opacity)
        if include_shadow:
            effects = self.text_shadow(layer, style, sx)
            if effects is not None: rp.append(effects)

    def outer_stroke(self, style):
        """字下纯色描边且字面为不透明纯色时，返回 (颜色, 不透明度, 露在字外的宽度)；否则 None。

        PowerPoint 的文字轮廓线压在字身上，无法放到字下；这类描边改由字身后的外发光表示，字身保持完整。
        同时有发光加阴影两层光效时，外发光与阴影槽位不够，仍用轮廓线。
        """
        stroke, width = style.get('stroke', 'none'), float(style.get('stroke-width', 1))
        fill, opacity = style.get('fill', 'black'), float(style.get('opacity', 1))
        order = style.get('paint-order', 'normal').split()
        below = 'stroke' in order and ('fill' not in order or order.index('stroke') < order.index('fill'))
        shadow = self.defs['filters'].get(reference(style.get('filter')))
        if (stroke == 'none' or width <= 0 or reference(stroke) or not below or fill == 'none' or reference(fill)
                or opacity*float(style.get('fill-opacity', 1)) != 1 or (shadow and ('lights' in shadow or shadow['count'] > 1))
                or width/2 > TEXT_STROKE_GLOW_MAX_PX):
            return None
        return stroke, opacity*float(style.get('stroke-opacity', 1)), width/2

    def text_shadow(self, layer, style, sx):
        shadow = self.defs['filters'].get(reference(style.get('filter')))
        outline = self.outer_stroke(style)
        if outline:
            effects = node('a:effectLst')
            glow = node('a:glow', effects, rad=max(1, emu(outline[2]*TEXT_STROKE_GLOW*sx)))
            from PIL import ImageColor
            clr = node('a:srgbClr', glow, val=''.join(f'{v:02X}' for v in ImageColor.getrgb(outline[0])[:3]))
            if outline[1] < 1:
                node('a:alpha', clr, val=round(outline[1]*100000))
            if shadow and shadow['dx'] == shadow['dy'] == 0:
                # 外发光已用于描边，零偏移光晕改为零距离的柔和阴影。
                halo = node('a:outerShdw', effects, blurRad=emu(shadow['std']*TEXT_HALO_BLUR*sx), dist=0, dir=0, algn='ctr', rotWithShape=0)
                from PIL import ImageColor
                clr = node('a:srgbClr', halo, val=''.join(f'{v:02X}' for v in ImageColor.getrgb(shadow['color'])[:3]))
                node('a:alpha', clr, val=round(100000*min(1, TEXT_HALO_ALPHA*shadow['opacity']*float(style.get('opacity', 1)))))
                self.warn(layer, 'Text glow is mapped approximately to PowerPoint; verify it in the target client')
                return effects
            if not shadow:
                return effects
        if shadow:
            effects = effects if outline else node('a:effectLst')
            if 'lights' in shadow:
                if __package__:
                    from .pptx_graphics import gaussian_glow_fit
                else:
                    from pptx_graphics import gaussian_glow_fit
                back, front = shadow['lights']
                radius, alpha = gaussian_glow_fit()
                glow = node('a:glow',effects,rad=emu(radius*front['sigma']*sx))
                clr = node('a:srgbClr',glow,val=front['color'][1:].upper())
                node('a:alpha',clr,val=round(100000*alpha*front['opacity']*float(style.get('opacity',1))))
                shadow = {**back,'std':back['sigma']}
            elif shadow['count'] > 1:
                self.warn(layer, 'Only the first text shadow is exported to PowerPoint')
            elif shadow['dx'] == shadow['dy'] == 0:
                # 零偏移单层光影按外发光导出（用户 2026-11-25 Mac 判读：按外阴影近似、按图形高斯拟合换算都偏小）。
                radius, alpha = TEXT_GLOW_RADIUS, TEXT_GLOW_ALPHA
                # 源发光取字面加描边的外沿；PowerPoint 从字形外沿起算，补上描边露在外侧的半宽。
                outline = float(style.get('stroke-width', 0))/2 if style.get('stroke', 'none') != 'none' else 0
                glow = node('a:glow', effects, rad=emu((radius*shadow['std']+outline)*sx))
                from PIL import ImageColor
                clr = node('a:srgbClr', glow, val=''.join(f'{v:02X}' for v in ImageColor.getrgb(shadow['color'])[:3]))
                node('a:alpha', clr, val=round(100000*min(1, alpha*shadow['opacity']*float(style.get('opacity', 1)))))
                self.warn(layer, 'Text glow is mapped approximately to PowerPoint; verify it in the target client')
                return effects
            distance = math.hypot(shadow['dx'], shadow['dy'])*sx
            direction = math.degrees(math.atan2(shadow['dy'], shadow['dx'])) % 360
            outer = node('a:outerShdw', effects, blurRad=emu(shadow['std']*2*sx), dist=emu(distance),
                         dir=round(direction*60000), algn='ctr', rotWithShape=0)
            color_node = node('a:srgbClr', outer)
            from PIL import ImageColor
            color_node.set('val', ''.join(f'{v:02X}' for v in ImageColor.getrgb(shadow['color'])[:3]))
            opacity = float(style.get('opacity', 1))
            if shadow['opacity']*opacity < 1:
                node('a:alpha', color_node, val=round(shadow['opacity']*opacity*100000))
            self.warn(layer, 'Text shadow blur is mapped approximately to PowerPoint; verify it in the target client')
            return effects
        return None

    def textbox_shadow(self, layer, lines, sx):
        """统一阴影作用于文字的实际 alpha；半透明正文不能在阴影颜色上重复乘透明度。"""
        runs = [run for line in lines for run in line['runs']]
        effects = [self.text_shadow(layer, {**run['style'], 'opacity':1}, sx) for run in runs]
        if not any(effect is not None for effect in effects): return None
        uniform = all(not run.get('emoji')
                    and self.defs['filters'].get(reference(style.get('filter')))
                    for run in runs for style in [run['style']])
        if uniform and all(effect is not None and ET.tostring(effect) == ET.tostring(effects[0]) for effect in effects):
            return effects[0]
        self.warn(layer, 'Text shadow remains run-level for mixed effects or complex text paint; LibreOffice may omit it')
        return None

    def text_overline(self, group, layer, run, matrix):
        """上划线保留为同组原生矩形；直接在 PPTX 改字后需手动调整线长。"""
        if run['font_data'] is not None:
            with TTFont(io.BytesIO(run['font_data']), lazy=True) as font:
                position, thickness = font_decoration_metrics(font)['overline']
        else:
            position, thickness = .975, .05
            self.warn(layer, 'Overline position is approximate because source font metrics are unavailable')
        width = run['width']
        if width <= 0: return
        height = max(1, thickness*run['size'])
        top = run['baseline']-position*run['size']-height/2
        corners = [point(matrix, (x,y)) for x,y in (
            (run['x'],top), (run['x']+width,top),
            (run['x']+width,top+height), (run['x'],top+height))]
        left, upper = min(x for x,y in corners), min(y for x,y in corners)
        w, h = max(x for x,y in corners)-left, max(y for x,y in corners)-upper
        operations = [('moveTo', ((corners[0][0]-left,corners[0][1]-upper),))]
        operations.extend(('lineTo', ((x-left,y-upper),)) for x,y in corners[1:])
        operations.append(('closePath', ()))
        style = run['style']
        self.shape(group, {**layer, 'crop':{'width':w,'height':h}}, operations, IDENTITY,
                   {**style, 'stroke':'none'}, suffix=' overline')
        prop = group[-1].find('p:spPr', NS)
        prop.find('a:xfrm/a:off', NS).attrib.update(x=str(emu(left)), y=str(emu(upper)))
        shadow = self.text_shadow(layer, {**style, 'opacity':1}, math.hypot(matrix[0],matrix[1]))
        if shadow is not None: prop.append(shadow)
        self.warn(layer, 'Overline is an editable shape grouped with text; resize it after editing text in PowerPoint')

    def group_positioned_columns(self, root, layout, by_element):
        """同段落逐字定位的直立字保留各自的行距与缩进，共用一个可编辑框。"""
        blocks = text_blocks(root)
        columns = set()
        if not layout or len(blocks) != len(layout):
            return columns
        parents = {child: parent for parent in root.iter() for child in parent}

        def column_key(pair):
            block, line = pair
            if (line.get('writing_mode') in ('vertical-rl', 'vertical-lr') and line.get('paragraph_id')
                    and len(line.get('text', '')) == 1
                    and len(block) == 1 and block[0] in by_element):
                lines = by_element[block[0]]
                if len(lines) == 1 and tuple(lines[0]['matrix'][:4]) == IDENTITY[:4] and len(lines[0]['runs']) == 1:
                    run = lines[0]['runs'][0]
                    if run['text'] and 'vert' in run['style'].get('font-feature-settings', ''):
                        return parents[block], line['paragraph_id'], line['writing_mode']
            return None

        for key, members in groupby(zip(blocks, layout), key=column_key):
            if key is None:
                continue
            glyphs = [block for block, _ in members]
            if len(glyphs) < 2:
                continue
            parent = key[0]
            first = list(parent).index(glyphs[0])
            if list(parent)[first:first+len(glyphs)] != glyphs:
                continue
            lines = [by_element[g[0]][0] for g in glyphs]
            centers, baselines, sizes = [], [], []
            for line in lines:
                run = line['runs'][0]
                x, y = point(line['matrix'], (run['x'], run['baseline']))
                centers.append(x + (run['ink'][0] + run['ink'][2]) / (2 * len(run['text'])))
                baselines.append(y)
                sizes.append(run['size'])
            if max(centers)-min(centers) > max(sizes)*.8 or any(b <= a for a, b in zip(baselines, baselines[1:])):
                continue
            column = ET.Element(glyphs[0].tag, {'aria-label': ''.join(''.join(g.itertext()) for g in glyphs)})
            columns.add(column)
            parent.insert(first, column)
            for glyph in glyphs:
                parent.remove(glyph)
                column.append(glyph)
        return columns

    def vertical_block_textbox(self, group, layer, block, by_element):
        """显式多列块导出一个原生文字对象，正文按列序保留。"""
        columns = []
        for col in block:
            if col.get('data-vertical-column') != 'true':
                continue
            lines = [line for element in col.iter() for line in by_element.get(element, [])]
            if not lines:
                raise ValueError('多列文字缺少可导出的列布局')
            runs, centers = [], []
            reference = next((line for line in lines if line['runs'][0]['text'].strip()), lines[0])
            ref = reference['runs'][0]
            l, t, r, b = ref['ink']
            blank_center = (ref['x']+(l+r)/2, ref['baseline']+(t+b)/2)
            for line in lines:
                if tuple(line['matrix'][:4]) != IDENTITY[:4] or len(line['runs']) != 1:
                    raise ValueError('多列原生文字仅支持无旋转的直立字形')
                run = line['runs'][0]
                l, t, r, b = run['ink']
                centers.append(point(line['matrix'], (run['x']+(l+r)/2, run['baseline']+(t+b)/2)
                                     if run['text'].strip() else blank_center))
                runs.append(run)
            columns.append((col, runs, centers, [line['matrix'][5] for line in lines]))
        size = max(r['size'] for _, runs, _, _ in columns for r in runs)
        xs = [sum(x for x, _ in centers)/len(centers) for _, _, centers, _ in columns]
        tops = [centers[0][1] for _, _, centers, _ in columns]
        top = min(tops)-size*.54
        left = min(xs)-size*.4
        normalized = []
        for index, (col, runs, centers, origins) in enumerate(columns):
            pen = tops[index]-min(tops)
            flow = []
            step = float(col.get('data-column-step'))
            for i, run in enumerate(runs):
                advance = origins[i+1]-origins[i] if i+1<len(runs) else step
                if advance <= 0:
                    advance = step
                flow.append({**run, 'paintPosition':(run['x'],run['baseline']), 'x':pen,
                             'baseline':size+index*size, 'width':advance,
                             'style':{**run['style'], 'letter-spacing':advance-run['size']}})
                pen += advance
            normalized.append({'matrix':IDENTITY, 'baseline':size+index*size, 'runs':flow})
        self.textbox(group, layer, normalized, semantic_block=True, positioned_column=True)
        shape = group.findall('p:sp', NS)[-1]
        body = shape.find('p:txBody/a:bodyPr', NS)
        direction = block.get('data-vertical-block')
        body.set('vert', 'mongolianVert' if direction == 'vertical-lr' else 'eaVert')
        xf = shape.find('p:spPr/a:xfrm', NS)
        bottom = max(centers[-1][1]+size*.6 for _, _, centers, _ in columns)
        xf.find('a:off', NS).attrib.update(x=str(emu(left)), y=str(emu(top)))
        xf.find('a:ext', NS).attrib.update(cx=str(emu(max(xs)-min(xs)+size)), cy=str(emu(bottom-top)))
        for index, paragraph in enumerate(shape.findall('p:txBody/a:p', NS)):
            pp = paragraph.find('a:pPr', NS)
            pp.set('marL', str(emu(tops[index]-min(tops))))
            pp.set('indent', '0')
            cross = abs(xs[index+1]-xs[index]) if index+1<len(xs) else abs(xs[-1]-xs[-2]) if len(xs)>1 else size*1.2
            pp.find('a:lnSpc/a:spcPts', NS).set('val', str(max(1,round(cross*75))))
            for name in ('a:spcBef','a:spcAft'):
                pp.find(name+'/a:spcPts', NS).set('val','0')
            for text in paragraph.findall('.//a:t', NS):
                text.set('{http://www.w3.org/XML/1998/namespace}space', 'preserve')
        shape.find('p:nvSpPr/p:cNvPr', NS).set('name', layer['boxId']+' '+block.get('aria-label',''))
        self.warn(layer, '多列竖排保留一个可编辑文本框；原生排版可能近似逐字错位，请在目标客户端检查。')
        if direction == 'vertical-lr':
            # 支持向右换列的客户端使用整块；兼容客户端用原始字形基线和列缩进排成可编辑文本框。
            group.remove(shape)
            alternate = node('mc:AlternateContent', group)
            node('mc:Choice', alternate, Requires='a14', **{'xmlns:a14':NS['a14']}).append(shape)
            fallback = node('mc:Fallback', alternate)
            for col, runs, _, _ in columns:
                lines = [line for element in col.iter() for line in by_element.get(element, [])]
                first = len(fallback)
                self.textbox(fallback, layer, lines, semantic_block=True, positioned_column=True)
                fallback[first].find('p:nvSpPr/p:cNvPr', NS).set(
                    'name', layer['boxId']+' '+''.join(run['text'] for run in runs))

    def vertical_textbox(self, group, layer, lines):
        """把同一语义列中直立、向下排的字形恢复为原生东亚竖排。"""
        if len(lines) < 2 or any(len(line['runs']) != 1 for line in lines):
            return False
        runs = [line['runs'][0] for line in lines]
        if any(tuple(line['matrix'][:4]) != IDENTITY[:4] for line in lines):
            return False
        if any('vert' not in run['style'].get('font-feature-settings', '') or run.get('emoji')
               or run['style'].get('text-decoration', 'none') not in ('', 'none') for run in runs):
            return False
        centers = []
        for line, run in zip(lines, runs):
            l, t, r, b = run['ink']
            centers.append(point(line['matrix'], (run['x'] + (l+r)/2, run['baseline'] + (t+b)/2)))
        size = max(run['size'] for run in runs)
        if (max(x for x, _ in centers) - min(x for x, _ in centers) > size*.8
                or any(y2 <= y1 for (_, y1), (_, y2) in zip(centers, centers[1:]))):
            return False
        # 竖排的字符推进由排版引擎决定；字距取首末字中心之间的实际平均推进。
        advance = (lines[-1]['matrix'][5] - lines[0]['matrix'][5]) / (len(runs) - 1)
        if advance <= 0 or any(abs((b['matrix'][5] - a['matrix'][5]) - advance) > 1
                               for a, b in zip(lines, lines[1:])):
            return False
        width = size
        left = sum(x for x, _ in centers)/len(centers) - width/2 + size*.1
        top = centers[0][1] - size*.54
        flow = []
        for run in runs:
            style = {**run['style'], 'letter-spacing':advance-run['size']}
            flow.append({**run, 'paintPosition':(run['x'],run['baseline']), 'x':0, 'baseline':size, 'style':style})
        self.textbox(group, layer, [{'matrix':IDENTITY, 'baseline':size, 'runs':flow}])
        shape = group.findall('p:sp', NS)[-1]
        body = shape.find('p:txBody/a:bodyPr', NS)
        body.set('vert', 'eaVert')
        paragraph = shape.find('p:txBody/a:p/a:pPr', NS)
        paragraph.remove(paragraph.find('a:lnSpc', NS))
        xf = shape.find('p:spPr/a:xfrm', NS)
        xf.find('a:off', NS).attrib.update(x=str(emu(left)), y=str(emu(top)))
        xf.find('a:ext', NS).attrib.update(cx=str(emu(width)), cy=str(emu(advance*(len(runs)-1)+size)))
        # 同样式相邻字合成一个运行，后续改字继承同一填充。
        previous = None
        for run in shape.findall('p:txBody/a:p/a:r', NS):
            prop = run.find('a:rPr', NS)
            if previous is not None and ET.tostring(prop) == ET.tostring(previous.find('a:rPr', NS)):
                previous.find('a:t', NS).text += run.findtext('a:t', namespaces=NS)
                shape.find('p:txBody/a:p', NS).remove(run)
            else:
                previous = run
        return True

    def textbox(self, group, layer, lines, shared_wordart=False, semantic_block=False, positioned_column=False):
        """保留独立文字的原始定位，同一图层仍由外层组统一移动。"""
        if not lines: return
        if len(lines) > 1 and not semantic_block:
            # 同基线的独立片段共用笔画框定位，避免艺术字与普通行框由客户端分别解释基线。
            key = lambda line: (tuple(line['matrix']), line['baseline'])
            art_lines = {key(line) for line in lines if len(line['runs']) == 1
                         and wordart_eligible(line['runs'][0]) and line['runs'][0].get('paintInk')}
            for line in lines:
                self.textbox(group, layer, [line], shared_wordart=key(line) in art_lines)
            return
        matrix = lines[0]["matrix"]
        a,b,c,d,e,f = matrix; sx,sy = math.hypot(a,b),math.hypot(c,d)
        determinant = a*d-b*c
        if sx < 1e-9 or sy < 1e-9 or abs(determinant) < 1e-9: raise ValueError("Degenerate text transform")
        if abs(a*c+b*d) > .001*sx*sy:
            self.warn(layer, "Skewed SVG text retains editable content and rotation; PowerPoint cannot preserve text shear exactly")
        inverse = (d/determinant,-b/determinant,-c/determinant,a/determinant,
                   (c*f-d*e)/determinant,(b*e-a*f)/determinant)
        normalized = []
        for line in lines:
            relative = multiply(inverse,line["matrix"])
            if any(abs(relative[i]-IDENTITY[i]) > .001 for i in range(4)):
                self.warn(layer,"Independent SVG text transforms merged into one editable layer textbox; check rotation and layout")
            # 连续片段在同一坐标系中保留富文本顺序。
            for run in line["runs"]:
                x,y = point(relative,(run["x"],run["baseline"]))
                line_y = point(relative,(run["x"],line["baseline"]))[1]
                if not normalized or abs(normalized[-1]["baseline"]-line_y) > .01:
                    normalized.append({"runs":[],"baseline":line_y})
                normalized[-1]["runs"].append({**run,"x":x,"baseline":y})
        left = min(r["x"] for line in normalized for r in line["runs"])
        # 演示文稿按字号定义文字行框：基线上方1em、下方0.2em；字体笔画度量只用于字宽和裁切检查。
        # 独立定位后不再以字体ascent/descent代替此行框，避免不同字体产生系统性基线偏移。
        top = min(r["baseline"]-r["size"] for line in normalized for r in line["runs"])
        right = max(r["x"]+r["width"] for line in normalized for r in line["runs"])
        bottom = max(r["baseline"]+r["size"]*.2 for line in normalized for r in line["runs"])
        width,height = max(1,right-left+2),max(1,bottom-top+2)
        runs = [run for line in normalized for run in line['runs']]
        complex_paint = any(reference(run['style'].get('fill')) or
                            (run['style'].get('stroke','none') != 'none' and float(run['style'].get('stroke-width',1)) > 0)
                            for run in runs)
        wordart = (complex_paint or shared_wordart) and len(runs) == 1 and wordart_eligible(runs[0])
        if wordart and runs[0].get('paintInk') is None:
            run = runs[0]
            resolved = self.embedded_fonts.layout_face(run['font_face'],
                kerning=run['style'].get('font-kerning') != 'none',
                ligatures=run['style'].get('font-variant-ligatures') != 'none', text=run['text'])
            run['paintInk'] = text_paint_ink(text_face(io.BytesIO(resolved['data']), run['size'], run['text']),
                                           run['text'], float(run['style'].get('letter-spacing',0)))
        wordart = wordart and runs[0].get('paintInk') is not None
        paint_box = None
        if wordart:
            run = runs[0]; ink = run['paintInk']
            ink_left, ink_top = run['x']+ink[0], run['baseline']+ink[1]
            ink_width, ink_height = ink[2]-ink[0], ink[3]-ink[1]
            paint_box = (ink_left*sx, ink_top*sy, (ink_left+ink_width)*sx, (ink_top+ink_height)*sy)
        elif complex_paint:
            self.warn(layer, 'Mixed or decorated text retains native run paint; LibreOffice may simplify its gradient or outline')
        angle = math.atan2(b,a)
        frame_left,frame_top,frame_width,frame_height = (ink_left,ink_top,ink_width,ink_height) if wordart else (left,top,width,height)
        origin = point(matrix,(frame_left,frame_top))
        center = (origin[0]+math.cos(angle)*frame_width*sx/2-math.sin(angle)*frame_height*sy/2,
                  origin[1]+math.sin(angle)*frame_width*sx/2+math.cos(angle)*frame_height*sy/2)
        shape = node("p:sp",group); self.identity(shape,layer["boxId"]+" text",textbox=True)
        prop = node("p:spPr",shape)
        self.xfrm(prop,center[0]-frame_width*sx/2,center[1]-frame_height*sy/2,frame_width*sx,frame_height*sy,
                   rot=round(math.degrees(angle)*60000)%21600000)
        node("a:avLst",node("a:prstGeom",prop,prst="rect")); node("a:noFill",prop)
        node("a:noFill",node("a:ln",prop))
        shadow = self.textbox_shadow(layer, normalized, sx)
        if shadow is not None: prop.append(shadow)
        body = node("p:txBody",shape)
        body_prop = node("a:bodyPr",body,wrap="none",lIns=0,tIns=0,rIns=0,bIns=0,anchor="t",spcFirstLastPara=1)
        if wordart:
            body_prop.set('fromWordArt','1')
            node('a:avLst', node('a:prstTxWarp',body_prop,prst='textPlain'))
        node("a:noAutofit",body_prop); node("a:lstStyle",body)
        previous_bottom = top
        for line in normalized:
            runs = line["runs"]; baseline = line["baseline"]
            ascent = max(r["size"]+baseline-r["baseline"] for r in runs)
            descent = max(r["size"]*.2+r["baseline"]-baseline for r in runs)
            gap = baseline-ascent-previous_bottom
            leading = ascent + descent
            if positioned_column and line is not normalized[0]:
                # 固定行距按上下两行目标底边之差计算，保留书法笔画之间的交叠。
                leading += gap
                gap = 0
            if gap < -.01: self.warn(layer,"Overlapping SVG text lines share one textbox; check native paragraph spacing")
            paragraph = node("a:p",body)
            pp = node("a:pPr",paragraph,algn="l",marL=emu((runs[0]["x"]-left)*sx),marR=0,indent=0)
            node("a:spcPts",node("a:lnSpc",pp),val=max(1,round(leading*sy*75)))
            node("a:spcPts",node("a:spcBef",pp),val=max(0,round(gap*sy*75)))
            node("a:spcPts",node("a:spcAft",pp),val=0)
            # 同一行的相邻片段可能跨边界形成连字或字偶距。
            for _, adjacent in groupby(runs, key=lambda r: (id(r['font_face']), r.get('emoji'),
                    r['style'].get('font-kerning'), r['style'].get('font-variant-ligatures'))):
                group_runs = list(adjacent)
                content = ''.join(r['text'] for r in group_runs)
                for r in group_runs:
                    r['layoutText'] = content
            for run in runs:
                native = node("a:r",paragraph); style = run["style"]
                size = max(100,min(400000,round(run["size"]*sy*75)))
                variation = style.get("font-variation-settings", "")
                axes = self.font_axes(style)
                if variation and variation != "normal" and not axes:
                    self.warn(layer, "SVG variable font axes require visual review in PowerPoint")
                if "font-feature-settings" in style and not run.get("emoji"): self.warn(layer, "SVG font features require visual review in PowerPoint")
                tracking = float(style.get("letter-spacing",0))
                resolved = self.embedded_fonts.wordart_face(run['font_face']) if wordart else run['font_face']
                if not run.get('emoji'):
                    resolved = self.embedded_fonts.layout_face(resolved,
                        kerning=style.get('font-kerning') != 'none',
                        ligatures=style.get('font-variant-ligatures') != 'none', text=run['layoutText'])
                if (style.get('font-variant-ligatures') == 'none' and resolved['data'] is not None and not run.get('emoji')
                        and ligatures_change(resolved['data'], run['layoutText'])):
                    self.warn(layer,'Official font layout tables are retained; disabled SVG ligatures require visual review in PowerPoint/WPS.')
                self.fonts.add(resolved['family'])
                attrs = {"sz":size,"b":int(resolved['bold']),"i":int(resolved['italic']),
                         "spc":round(tracking*sx*75),"dirty":0}
                if style.get("font-kerning") == "none": attrs["kern"] = 400000
                if abs(run["baseline"]-baseline) > .01:
                    attrs["baseline"] = round((baseline-run["baseline"])/run["size"]*100000)
                decoration = style.get("text-decoration","")
                if style.get('data-text-transform')=='uppercase': attrs['cap']='all'
                if "underline" in decoration or style.get('data-native-underline')=='true': attrs["u"] = "sng"
                if "line-through" in decoration: attrs["strike"] = "sngStrike"
                if abs(sx/sy-1) > .01: self.warn(layer,"Nonuniform text scaling needs visual review in PowerPoint")
                self.embedded_fonts.add(resolved['family'],resolved['data'],attrs["b"],attrs["i"],self.slide_number,layer["boxId"],face=resolved,text=run["text"])
                rp = node("a:rPr",native,**attrs)
                if "overline" in decoration:
                    self.text_overline(group, layer, run, matrix)
                run_box=paint_box
                if run_box is None and any(reference(style.get(k)) in self.defs['gradients'] for k in ('fill','stroke')):
                    x,y=run.get('paintPosition',(run['x'],run['baseline']))
                    l,t,r,b=run['ink']
                    if r>l and b>t:
                        run_box=((x+l)*sx,(y+t)*sy,(x+r)*sx,(y+b)*sy)
                self.run_paint(rp,layer,style,sx,sy,include_shadow=shadow is None,paint_box=run_box,
                               positioned_column=positioned_column,material_context=(style.get('_material_matrix',matrix),(center[0]-frame_width*sx/2,center[1]-frame_height*sy/2)))
                if style.get('data-native-underline')=='true':
                    if 'data-underline-width' in style:
                        node('a:uLn', rp, w=max(1,emu(float(style['data-underline-width'])*sy)))
                    if 'data-underline-color' in style:
                        color(node('a:uFill',rp), style['data-underline-color'], float(style.get('opacity',1))*float(style.get('fill-opacity',1)))
                for kind in ("latin","ea","cs"): node("a:"+kind,rp,typeface=resolved['family'])
                text = node("a:t",native); text.set("{http://www.w3.org/XML/1998/namespace}space","preserve"); text.text = run["text"]
                l,t,r,bottom_ink = run["ink"]
                run_y = run["baseline"]
                corners = [point(matrix,(px,py)) for px,py in ((run["x"]+l,run_y+t),(run["x"]+r,run_y+t),(run["x"]+l,run_y+bottom_ink),(run["x"]+r,run_y+bottom_ink))]
                if any(px < -1 or py < -1 or px > layer["crop"]["width"]+1 or py > layer["crop"]["height"]+1 for px,py in corners):
                    self.warn(layer,"Text bounds reach the SVG viewport; native PowerPoint text may reveal clipped glyph edges")
            node("a:endParaRPr",paragraph,sz=max(100,round(runs[-1]["size"]*sy*75)))
            previous_bottom = baseline+descent

    @staticmethod
    def font_weight(style):
        for tag,value in Slide.font_axes(style):
            if tag == "wght": return value
        value = str(style.get("font-weight",400))
        return {"normal":400,"bold":700}[value] if value in ("normal","bold") else float(value)

    @staticmethod
    def font_axes(style):
        return [(tag,float(value)) for tag,value in re.findall(
            r'''["']([A-Za-z0-9]{4})["']\s*(%s)''' % NUMBER,style.get("font-variation-settings",""))]

    def merge_paragraph(self, group, rows, shapes):
        """复用逐行导出的原生字形与缩进，只合并同一源码段落的普通横排文字。"""
        frames = []
        rotation = shapes[0].find('p:spPr/a:xfrm', NS).get('rot', '0') if shapes[0].find('p:spPr/a:xfrm', NS) is not None else '0'
        for shape in shapes:
            body = shape.find('p:txBody', NS)
            transform = shape.find('p:spPr/a:xfrm', NS)
            if (body is None or transform is None or transform.get('rot', '0') != rotation
                    or transform.get('flipH') or transform.get('flipV')
                    or len(body.findall('a:p', NS)) != 1
                    or body.find('a:bodyPr', NS).get('fromWordArt')
                    or body.find('a:bodyPr', NS).get('vert')
                    or shape.find('.//a:effectLst', NS) is not None
                    or shape.find('.//a:gradFill', NS) is not None
                    or shape.find('.//a:blipFill', NS) is not None):
                return False
            off, ext = transform.find('a:off', NS), transform.find('a:ext', NS)
            frames.append((int(off.get('x')), int(off.get('y')), int(ext.get('cx')), int(ext.get('cy'))))
        # 同角度旋转的各行绕自身中心旋转；先绕首行中心反向旋转到同一未旋转坐标系，合并后再转回。
        angle = math.radians(int(rotation)/60000)
        pivot = (frames[0][0]+frames[0][2]/2, frames[0][1]+frames[0][3]/2)
        def turn(cx, cy, sign):
            dx, dy = cx-pivot[0], cy-pivot[1]
            c, s = math.cos(angle), math.sin(sign*angle)
            return pivot[0]+dx*c-dy*s, pivot[1]+dx*s+dy*c
        if angle:
            frames = [(round(cx-w/2), round(cy-h/2), w, h) for (cx, cy), (x, y, w, h) in
                      ((turn(x+w/2, y+h/2, -1), (x, y, w, h)) for x, y, w, h in frames)]

        if rows is None:
            # 老场景仅记录 paragraph_id；相邻行还须在同一列内自上而下排布。
            for upper, lower in zip(frames, frames[1:]):
                x, y, w, h = upper
                nx, ny, nw, nh = lower
                if ny-y < min(h,nh)/2 or x+w <= nx or nx+nw <= x:
                    return False
            rows = [{'empty':False} for _ in shapes]
        # 空行没有字形框，用同一源码的基线差保留其高度和编辑位置。
        first = next(i for i, row in enumerate(rows) if not row['empty'])
        left = min(frame[0] for frame in frames)
        right = max(x+w for x,y,w,h in frames)
        paragraphs = []
        visible = iter(zip(shapes, frames))
        first_para = shapes[0].find('p:txBody/a:p', NS)
        tops, bottoms = [], []
        for row in rows:
            if row['empty']:
                para = copy.deepcopy(first_para)
                for run in para.findall('a:r', NS):
                    para.remove(run)
                x, y, w, h = frames[0]
                y += emu(row['baseline_y'] - rows[first]['baseline_y'])
            else:
                shape, (x,y,w,h) = next(visible)
                para = copy.deepcopy(shape.find('p:txBody/a:p', NS))
            props = para.find('a:pPr', NS)
            props.set('marL', str(int(props.get('marL', 0)) + x-left))
            spacing = props.find('a:lnSpc/a:spcPts', NS)
            top = round(y * 75 / EMU)
            bottom = top + int(spacing.get('val'))
            if bottoms:
                if bottom <= bottoms[-1]:
                    return False
                spacing.set('val', str(bottom-bottoms[-1]))
            tops.append(y)
            bottoms.append(bottom)
            paragraphs.append(para)
        body = shapes[0].find('p:txBody', NS)
        body.remove(first_para)
        body.extend(paragraphs)
        frame = shapes[0].find('p:spPr/a:xfrm', NS)
        height = max(y+h for x,y,w,h in frames)
        if rows[-1]['empty']:
            height = max(height, tops[-1] + frames[0][3])
        width, height = right-left, height-tops[0]
        cx, cy = turn(left+width/2, tops[0]+height/2, 1)
        frame.find('a:off', NS).attrib.update(x=str(round(cx-width/2)), y=str(round(cy-height/2)))
        frame.find('a:ext', NS).attrib.update(cx=str(width), cy=str(height))
        for shape in shapes[1:]:
            group.remove(shape)
        return True

    def content_layer(self, group, layer):
        """按内容单元导出；未支持的数学或局部字效明确回退，不吞掉同行普通文字。"""
        if __package__:
            from .pptx_graphics import render_svg
            from .pptx_math import append_native_math, UnsupportedMath
            from .pptx_text_glow import fit_svg_glows
        else:
            from pptx_graphics import render_svg
            from pptx_math import append_native_math, UnsupportedMath
            from pptx_text_glow import fit_svg_glows
        source = asset(self.run, layer['svg']).read_text()
        root = ET.fromstring(source)
        content = layer['textContent']
        origin = content['output_origin']
        fonts = layer_fonts(self.run, layer, source, self.scene)
        parts = []
        native_shapes = {}
        for index, line in enumerate(content['lines']):
            if line.get('native_group'):
                parts.append(dict(content_id=line['content_id'], representation='native_text_member', group=line['native_group']))
                continue
            native = line.get('native_markup')
            if native:
                wrapper = ET.fromstring('<svg xmlns="http://www.w3.org/2000/svg"><g transform="translate(%s %s)">%s</g></svg>' %
                                        (-origin[0], -origin[1], native))
                wrapper.set('width', str(layer['crop']['width']))
                wrapper.set('height', str(layer['crop']['height']))
                before = object_counts(group)
                native_layer = {**layer, 'editableKind':'text', 'editor':{'opacity':layer.get('editor', {}).get('opacity', 1)}}
                self.build_layer(native_layer, group=group, source=ET.tostring(wrapper, encoding='unicode'))
                record = self.layers.pop()
                counts = {key:value-before[key] for key,value in object_counts(group).items()}
                if line.get('source_paragraph') and line.get('writing_mode', 'horizontal-tb') == 'horizontal-tb' and counts == {'textboxes':1, 'images':0, 'shapes':0, 'imageFilledShapes':0}:
                    native_shapes[index] = group[-1]
                parts.append(dict(content_id=line['content_id'], representation='native_text' if counts['textboxes'] else 'raster',
                                  objectCounts=counts, materialBlocks=record.get('materialBlocks', [])))
                continue
            isolated = copy.deepcopy(root)
            parent = next((el for el in isolated if el.tag.split('}')[-1] == 'g'), None)
            if parent is None:
                raise ValueError('Missing structured content group')
            matches = [child for child in parent if child.get('data-content-index') == str(index)]
            if len(matches) != 1:
                raise ValueError('Content source and SVG differ')
            parent[:] = matches
            if line.get('path_layout'):
                arch = self.arc_wordart(group, layer, line, isolated, fonts, origin)
                if arch:
                    parts.append(dict(content_id=line['content_id'], representation='native_wordart', source_editable=True,
                                      text_editable=True, wordArt=arch))
                    self.warn(layer, 'Curved text uses a PowerPoint arch WordArt fitted to the source path; check the arc and letter spacing')
                    continue
                before = object_counts(group)
                self.build_layer({**layer, 'editableKind':'geometry', 'producer':'vector_svg', 'editor':{}}, group=group, source=ET.tostring(isolated, encoding='unicode'))
                record = self.layers.pop()
                counts = {key:value-before[key] for key,value in object_counts(group).items()}
                parts.append(dict(content_id=line['content_id'], representation='path_outlines' if counts['shapes'] and not counts['images'] else 'path_appearance', source_editable=True, text_editable=False, objectCounts=counts, parts=record.get('parts', [])))
                self.warn(layer, 'Content %s follows a curved baseline; PPTX keeps glyph outlines, so the text cannot be retyped in PowerPoint' % line['content_id'])
                continue
            # 单项复用最终图层；混排时只绘制当前单元，避免在公式预览里重复相邻正文。
            preview = render_svg(isolated, asset(self.run, layer['svg']).parent) if len(content['lines']) > 1 else None
            reason = 'native selection-paint or expanded-shadow export is not implemented'
            if line.get('content_type') == 'formula':
                try:
                    if self.texture_text != 'native' and (line.get('pattern_asset') or line.get('selection_assets')):
                        raise UnsupportedMath('Texture appearance mode explicitly requested')
                    if self.texture_text == 'effects-appearance' and any(line.get(key) for key in ('text_shadow','stroke','fill_gradient','selection_styles')):
                        raise UnsupportedMath('Effects appearance mode explicitly requested')
                    glows = fit_svg_glows(isolated, render_svg)
                    material = lambda paint: self.math_material(layer, paint['pattern_asset'], line['native_math']['frame']) if paint.get('pattern_asset') else None
                    parts.append(append_native_math(self, group, layer, line, origin, fallback=(preview, None), glows=glows, material_fill=material))
                    continue
                except UnsupportedMath as error:
                    reason = str(error)
            self.image(group, layer, preview)
            parts.append(dict(content_id=line['content_id'], representation='raster', source_format=line.get('content_type', 'text'), reason=reason))
            self.warn(layer, 'Content %s uses a PNG in PPTX: %s' % (line['content_id'], reason))
        paragraphs = {}
        for paragraph in content.get('paragraphs', []):
            visible = [row for row in paragraph['rows'] if not row['empty']]
            if visible:
                key = (paragraph['content_id'], paragraph['source_revision'], visible[0]['content_id'])
                paragraphs[key] = (paragraph['rows'], visible)
        for index in native_shapes:
            source = content['lines'][index]['source_paragraph']
            key = (source['content_id'], source['source_revision'], parts[index]['content_id'])
            if key not in paragraphs:
                continue
            rows, visible = paragraphs[key]
            indices = range(index, index+len(visible))
            if any(i not in native_shapes or parts[i]['content_id'] != row['content_id']
                   or content['lines'][i]['text'] != row['text'] for i,row in zip(indices,visible)):
                continue
            if self.merge_paragraph(group, rows, [native_shapes[i] for i in indices]):
                for i in indices:
                    parts[i]['paragraph'] = source['content_id']
                    if i != index:
                        parts[i].update(representation='native_text_member', group=parts[index]['content_id'])
                        parts[i].pop('objectCounts')
        self.layers.append(dict(id=layer['boxId'], label=layer.get('label') or layer['boxId'], kind='content',
                                objects=len(group)-2, objectCounts=object_counts(group), parts=parts))

    def arc_wordart(self, group, layer, line, isolated, fonts, origin):
        """沿圆弧排列、单一样式的文字导出为 PowerPoint 艺术字“上弯弧/下弯弧”，整句可改字。

        按各字基线位置拟合圆；文字顶部朝外（顺时针）用上弯弧，朝圆心（逆时针）用下弯弧。弧度取原文弧长，
        文本框为以圆心为中心、边长为两倍半径的正方形，再旋转到弧中点方向（用户 2026-11-25 Mac PowerPoint 选定）。
        拟合不上、带局部选区或特效时返回 None，仍按字形轮廓导出。
        """
        placements = line['path_layout']['placements']
        record = line['baseline_path']
        runs = line.get('style_runs') or [line]
        styles = {(r.get('font_family'), r.get('font_size_px'), r.get('font_weight'), r.get('font_style'), r.get('color')) for r in runs}
        effects = ('stroke', 'fill_gradient', 'fill_pattern', 'pattern_asset', 'text_shadow', 'text_decoration')
        if (len(placements) < 3 or record.get('orientation', 'tangent') != 'tangent' or line.get('selection_styles')
                or len(styles) != 1 or any(r.get(k) for r in [line, *runs] for k in effects)
                or (line.get('opacity') or 1) != 1):
            return None
        points = [(x-origin[0], y-origin[1]) for x, y in (p['baseline'] for p in placements)]
        # 代数法拟合圆：x²+y² + Dx + Ey + F = 0。
        rows = [(x, y, 1.0) for x, y in points]
        target = [-(x*x+y*y) for x, y in points]
        normal = [[sum(r[i]*r[j] for r in rows) for j in range(3)] for i in range(3)]
        rhs = [sum(r[i]*t for r, t in zip(rows, target)) for i in range(3)]
        try:
            import numpy
            d, e, f = numpy.linalg.solve(numpy.array(normal), numpy.array(rhs))
        except Exception:
            return None
        cx, cy = -d/2, -e/2
        radius = math.sqrt(max(0, cx*cx+cy*cy-f))
        if not radius or max(abs(math.hypot(x-cx, y-cy)-radius) for x, y in points) > max(1.5, .015*radius):
            return None
        thetas = [math.atan2(y-cy, x-cx) for x, y in points]
        # 文字前进方向与半径方向的关系决定上弯/下弯；各字都须一致（容差 10°）。
        def turn(value):
            return (value + math.pi) % (2*math.pi) - math.pi
        outward = all(abs(turn(p['angle']-(t+math.pi/2))) < math.radians(10) for p, t in zip(placements, thetas))
        inward = all(abs(turn(p['angle']-(t-math.pi/2))) < math.radians(10) for p, t in zip(placements, thetas))
        if outward == inward:
            return None
        distances = [p['distance'] for p in placements]
        sweep = math.degrees((distances[-1]-distances[0]) * len(placements)/(len(placements)-1) / radius)
        if not 1 < sweep < 340:
            return None
        middle = thetas[0] + turn(thetas[-1]-thetas[0])/2
        # 弯弧是文本框内切椭圆上的一段：用压扁的椭圆让文本框接近文字范围（用户 2026-11-25 选定参数角 ARC_FLATTEN_DEG 的方案）。
        # 椭圆参数角 u 处的点落在原弧两端：半宽 a = 弦长/(2 sin u)，半高 b = 拱高/(1-cos u)；弧本身超过 u 时用原圆。
        half = math.radians(sweep/2)
        u = max(math.radians(ARC_FLATTEN_DEG), half)
        chord, sag = 2*radius*math.sin(half), radius*(1-math.cos(half))
        semi_x, semi_y = chord/2/math.sin(u), sag/(1-math.cos(u))
        apex = (cx + radius*math.cos(middle), cy + radius*math.sin(middle))
        ex, ey = apex[0] - semi_y*math.cos(middle), apex[1] - semi_y*math.sin(middle)
        middle = math.degrees(middle)
        if outward:
            preset, adj, rotation = 'textArchUp', 270 - math.degrees(u), middle - 270
        else:
            preset, adj, rotation = 'textArchDown', 90 - math.degrees(u), middle - 90
        alias = next((el.get('font-family') for el in isolated.iter() if (el.get('font-family') or '').startswith('font-')), None)
        font = fonts.get(alias) if alias else None
        style = runs[0]
        weight = float(style.get('font_weight', 400))
        resolved = self.embedded_fonts.resolve(font[0] if font else style.get('font_family', 'Arial'), font[1] if font else None,
                                               weight, style.get('font_style') == 'italic')
        for warning in resolved['warnings']:
            self.warn(layer, warning)
        size = layer.get('editor') or {**layer['crop'], **(layer.get('placement') or {})}
        scale = self.scale * size['width'] / layer['crop']['width']
        shape = node('p:sp', group)
        self.identity(shape, layer['boxId']+' / '+line['content_id']+' [arch WordArt]', textbox=True)
        prop = node('p:spPr', shape)
        self.xfrm(prop, ex-semi_x, ey-semi_y, 2*semi_x, 2*semi_y, rot=round(rotation*60000) % 21600000)
        node('a:avLst', node('a:prstGeom', prop, prst='rect')); node('a:noFill', prop)
        body = node('p:txBody', shape)
        props = node('a:bodyPr', body, wrap='square', lIns=0, tIns=0, rIns=0, bIns=0, rtlCol=0, anchor='ctr')
        warp = node('a:prstTxWarp', props, prst=preset)
        node('a:gd', node('a:avLst', warp), name='adj', fmla=f'val {round(adj*60000) % 21600000}')
        node('a:lstStyle', body)
        paragraph = node('a:p', body); node('a:pPr', paragraph, algn='ctr')
        run = node('a:r', paragraph)
        # 字距写进 spc，文字自然长度与弧长一致，艺术字不再拉伸字形。
        attrs = {'lang': 'zh-CN', 'sz': max(100, min(400000, round(float(style.get('font_size_px', 16))*scale*75))),
                 'b': int(resolved['bold']), 'i': int(resolved['italic']),
                 'spc': round(float(style.get('letter_spacing_px') or 0)*scale*75), 'dirty': 0}
        rp = node('a:rPr', run, **attrs)
        color(rp, style.get('color', '#000000'), float(line.get('fill_opacity') or 1))
        for kind in ('latin', 'ea', 'cs'):
            node('a:'+kind, rp, typeface=resolved['family'])
        node('a:t', run).text = line['text']
        self.fonts.add(resolved['family'])
        self.embedded_fonts.add(resolved['family'], resolved['data'], attrs['b'], attrs['i'], self.slide_number, layer['boxId'],
                                face=resolved, text=line['text'])
        return {'preset': preset, 'sweepDeg': round(sweep, 2), 'radiusPx': round(radius, 2), 'rotationDeg': round(rotation, 2),
                'flattenDeg': round(math.degrees(u), 2), 'boxPx': [round(2*semi_x, 1), round(2*semi_y, 1)]}

    def math_material(self, layer, info, frame):
        pattern = ET.Element('pattern', patternUnits='userSpaceOnUse', width=str(info['width']), height=str(info['height']))
        if info.get('texture'):
            pattern.set('data-material', 'masked-texture-v1')
            mapping, origin = info['texture']['mapping'], info.get('page_origin', [0, 0])
            pattern.set('patternTransform', f"matrix({mapping['scale'][0]} 0 0 {mapping['scale'][1]} {mapping['origin'][0]-origin[0]} {mapping['origin'][1]-origin[1]})")
        ET.SubElement(pattern, 'image', href='textures/'+info['sha256']+'.png', width=str(info['width']), height=str(info['height']))
        return self.pattern_fill(layer, pattern, 1, material_context=(IDENTITY, (frame['x'], frame['y'])))

    def build_layer(self, layer, group=None, source=None, allow_slide_background=False):
        own_group = group is None
        kind = layer.get("editableKind","transform")
        if kind == 'background':
            if __package__:
                from .pptx_background import build_background, slide_fill
            else:
                from pptx_background import build_background, slide_fill
            source_bytes = asset(self.run, layer['svg']).read_bytes()
            report_bytes = asset(self.run, layer['backgroundReport']).read_bytes()
            report = json.loads(report_bytes)
            if 'backgroundReportSha256' in layer:
                if (hashlib.sha256(report_bytes).hexdigest() != layer['backgroundReportSha256'] or
                        hashlib.sha256(source_bytes).hexdigest() != report['svgSha256'] or
                        hashlib.sha256(asset(self.run, layer['image']).read_bytes()).hexdigest() != report['pngSha256']):
                    raise ValueError('Scripted background assets differ from the selected scene')
            root = ET.fromstring(source_bytes)
            parameters = report['parameters']
            size = (layer['crop']['width'],layer['crop']['height'])
            placement = {**layer['crop'], **(layer.get('placement') or {}), **layer.get('editor',{})}
            whole_slide = (self.offset == (0,0) and placement['x']==placement['y']==0 and
                           size==(placement['width'],placement['height']) and
                           size==(self.scene['canvas']['width'],self.scene['canvas']['height']))
            opacity = placement.get('opacity',1)
            if allow_slide_background and whole_slide and opacity==1 and slide_fill(self,root,parameters,size):
                parts = [{'paint':parameters['type'],'fill':'slide_background'}]
                counts = {'textboxes':0,'shapes':0,'images':0}
                objects = 0
            else:
                group = self.group(layer) if own_group else group
                parts = build_background(self, group, layer, root, parameters)
                if opacity<1:
                    effects=node('a:effectDag',group.find('p:grpSpPr',NS),type='tree')
                    node('a:alphaModFix',effects,amt=round(opacity*100000))
                counts, objects = object_counts(group), len(group)-2
            self.layers.append({'id':layer['boxId'], 'label':layer.get('label'), 'kind':kind,
                                'parts':parts, 'objects':objects, 'objectCounts':counts})
            return
        group = self.group(layer) if own_group else group
        if kind == 'formula':
            kind = 'text'
        if kind == 'content':
            self.content_layer(group, layer)
            return
        if kind in ("text","geometry"):
            source = source if source is not None else asset(self.run,layer["svg"]).read_text()
            if "<!DOCTYPE" in source or "<!ENTITY" in source: raise ValueError("Unsupported SVG XML declarations")
            root = ET.fromstring(source)
            original_text = ET.tostring(edit_svg(copy.deepcopy(root), {}))
            edit_warnings = []
            fonts = layer_fonts(self.run, layer, source, self.scene)
            root = edit_svg(root, layer.get('editor', {}), verified_flow_lines(source, layer), edit_warnings, fonts)
            for warning in edit_warnings: self.warn(layer, warning)
            if layer.get('producer') == 'vector_svg' or (kind == 'geometry' and root.find('.//{*}defs') is not None):
                if __package__:
                    from .pptx_graphics import GraphicExporter
                else:
                    from pptx_graphics import GraphicExporter
                parts = GraphicExporter(self, group, layer, root).build()
                counts = object_counts(group)
                self.layers.append({'id':layer['boxId'], 'label':layer.get('label') or layer['boxId'],
                                    'kind':'geometry' if counts['shapes'] else 'transform', 'objects':len(group)-2,
                                    'objectCounts':counts, 'parts':parts})
                return
            formula_materials = [n for n in root.iter() if n.get('data-formula-id')]
            if not formula_materials:
                formula_materials = [n for n in root.iter() if n.get('data-content-type')=='formula' and n.get('data-material')=='masked-texture-v1']
            formula_images, formula_results = [], []
            if formula_materials:
                if __package__:
                    from .texture_asset import raster_formula_material
                else:
                    from texture_asset import raster_formula_material
                parents = {child:parent for parent in root.iter() for child in parent}
                report_path=asset(self.run,layer['svg']).parent/'font-render.json'
                saved=json.loads(report_path.read_text()).get('formulas',[]) if report_path.is_file() else []
                for formula in formula_materials:
                    fallback = raster_formula_material(root,formula,asset(self.run,layer['svg']).parent)
                    identity=formula.get('data-formula-id','')
                    record=next((f for f in saved if identity=='formula-'+str(f.get('index'))),None)
                    labels=[n.get('aria-label') for n in formula.iter() if n.get('data-content-type')=='formula']
                    if record and record.get('source',{}).get('latex') not in labels:record=None
                    formula_images.append((fallback,record))
                    parents[formula].remove(formula)
            self.defs = effect_definitions(root)
            for face in list(fonts.values()):
                fonts.setdefault(face[0], face)
            text_lines = []
            by_element = {}
            bands = {}
            for element,style,matrix in svg_nodes(root):
                if element.tag.split('}')[-1] != 'text':
                    style = {**style, 'opacity': float(style.get('opacity', 1))*layer.get('editor', {}).get('opacity', 1)}
                if element.tag.split("}")[-1] == "text":
                    positioned = self.text(layer,element,style,matrix,fonts)
                    by_element[element] = positioned
                    text_lines.extend(positioned)
                elif element.get('data-decoration-span') is not None:
                    bands[element]=(element,style,matrix)
                else: self.geometry(group,layer,element,style,matrix)
            # 描边、阴影和渐变像素会进入图层 alpha，不能再用它测量字宽。
            painted = any(reference(style.get('filter')) or reference(style.get('fill'))
                          or style.get('stroke', 'none') != 'none'
                          or float(style.get('fill-opacity', 1)) != 1
                          or float(style.get('opacity', 1)) != 1
                          or style.get('text-decoration', 'none') != 'none'
                          for line in text_lines for run in line['runs'] for style in [run['style']])
            if kind == 'text' and not painted and ET.tostring(root) == original_text and all(
                    el.tag.split('}')[-1] == 'text' for el, _, _ in svg_nodes(root)):
                image_path = asset(self.run, layer['image'])
                layout = layer.get('textLayout', {})
                verified_layout = (image_path.is_file() and layout.get('svgSha256') == hashlib.sha256(source.encode()).hexdigest() and
                                   layout.get('imageSha256') == hashlib.sha256(image_path.read_bytes()).hexdigest())
                calibration = self.text_width_calibration.apply(text_lines, asset(self.run, layer['image']),
                    (layer['crop']['width'], layer['crop']['height']), layout.get('lines', []) if verified_layout else [])
            else:
                calibration = []
            materials = []
            flow = verified_flow_lines(source, layer)
            positioned_columns = self.group_positioned_columns(root, flow, by_element)
            blocks = text_blocks(root)
            row_shapes = {}
            for index, block in enumerate(blocks):
                elements = [block] if block in by_element else block.findall('.//{*}text')
                lines = [line for element in elements for line in by_element.get(element, [])]
                textures = {name for line in lines for run in line['runs']
                            if (name := reference(run['style'].get('fill'))) in self.defs['patterns']}
                if textures:
                    materials.append({'block':index, 'text':''.join(block.itertext()), 'editableText':self.texture_text=='native',
                                      'objectType':'textbox' if self.texture_text=='native' else 'picture',
                                      'tiles':sorted({self.defs['patterns'][name].find('{*}image').get('href') for name in textures})})
                native_effect = any(reference(style.get('stroke')) or reference(style.get('fill')) in self.defs['gradients']
                                    or reference(style.get('filter')) in self.defs['filters']
                                    for line in lines for run in line['runs'] for style in [run['style']])
                grouped_alpha = any(run['style'].get('data-line-opacity')=='true' for line in lines for run in line['runs'])
                outline = any(run['style'].get('stroke','none')!='none' for line in lines for run in line['runs'])
                if grouped_alpha and (native_effect or outline) and self.texture_text!='effects-appearance':
                    self.warn(layer,'原生文字将整行不透明度映射到绘制属性，描边和光影重叠处可能与 SVG 有差异。')
                decorated = block.get('data-decorated-line')=='true'
                if (textures and self.texture_text != 'native') or ((decorated or grouped_alpha or native_effect) and self.texture_text == 'effects-appearance'):
                    data, bounds = raster_text_block(root, index, dict((k,v) for k,v in fonts.items() if k.startswith('font-')),
                                                     asset(self.run,layer['svg']).parent, self.run)
                    self.image(group, layer, data, bounds, layer['boxId']+' '+''.join(block.itertext()))
                    label = '纹理' if textures else '特效'
                    self.warn(layer, f'第 {index+1} 个{label}文本块在兼容版中为图片，可移动，无法在 PPTX 直接改字。')
                    continue
                if vertical_block(block):
                    self.vertical_block_textbox(group, layer, block, by_element)
                    continue
                if block in positioned_columns:
                    self.textbox(group, layer, lines, semantic_block=True, positioned_column=True)
                    group[-1].find('p:nvSpPr/p:cNvPr', NS).set('name', layer['boxId']+' '+''.join(block.itertext()))
                    continue
                if block.get('aria-label') is not None and self.vertical_textbox(group, layer, lines):
                    group[-1].find('p:nvSpPr/p:cNvPr', NS).set('name',layer['boxId']+' '+''.join(block.itertext()))
                    continue
                first_shape = len(group)
                line_bands=[bands[n] for n in block if n in bands and n.get('data-native-underline')!='true']
                for band in line_bands:
                    if band[0].get('data-decoration-kind')!='line-through': self.geometry(group,layer,*band)
                self.textbox(group, layer, lines, semantic_block=decorated or block.get('data-text-block') == 'true' or
                             (block.tag.endswith('}text') and 'white-space:pre;' in block.get('style', '')
                              and len({run['size'] for line in lines for run in line['runs']}) == 1
                              and len({line['baseline'] for line in lines}) == 1))
                for band in line_bands:
                    if band[0].get('data-decoration-kind')=='line-through': self.geometry(group,layer,*band)
                if line_bands:self.warn(layer,'自定义装饰线导出为同组独立形状，直接在 PPTX 改字后需要调整线长。')
                if len(flow) == len(blocks) and len(group) == first_shape+1:
                    row = flow[index]
                    if row.get('writing_mode') == 'horizontal-tb' and row.get('paragraph_id'):
                        shown = ''.join(n.text or '' for n in group[-1].findall('p:txBody/a:p/a:r/a:t', NS))
                        if shown == row['text']:
                            row_shapes[index] = group[-1]
            for paragraph_id, members in groupby(enumerate(flow), key=lambda pair:pair[1].get('paragraph_id')):
                indices = [i for i, _ in members]
                if paragraph_id and len(indices) > 1 and all(i in row_shapes for i in indices):
                    self.merge_paragraph(group, None, [row_shapes[i] for i in indices])
            for fallback,record in formula_images:
                if __package__:
                    from .pptx_math import append_native_math,UnsupportedMath
                else:
                    from pptx_math import append_native_math,UnsupportedMath
                try:
                    if not record:raise UnsupportedMath('Native math metadata missing or stale; regenerate the formula layer')
                    line={**record['line'],'native_math':record['native_math']};origin=record['output_origin']
                    material=None
                    if record.get('pattern_asset'):
                        asset_info=record['pattern_asset'];frame=record['native_math']['frame']
                        pattern=ET.Element('pattern',patternUnits='userSpaceOnUse',width=str(asset_info['width']),height=str(asset_info['height']))
                        if asset_info.get('texture'):
                            pattern.set('data-material','masked-texture-v1')
                            m=asset_info['texture']['mapping'];page_origin=asset_info['page_origin']
                            pattern.set('patternTransform',f"matrix({m['scale'][0]} 0 0 {m['scale'][1]} {m['origin'][0]-page_origin[0]} {m['origin'][1]-page_origin[1]})")
                        ET.SubElement(pattern,'image',href='textures/'+asset_info['sha256']+'.png',width=str(asset_info['width']),height=str(asset_info['height']))
                        material=self.pattern_fill(layer,pattern,1,material_context=(IDENTITY,(frame['x'],frame['y'])))
                    formula_results.append(append_native_math(self,group,layer,line,origin,material_fill=material,fallback=fallback))
                except UnsupportedMath as error:
                    self.image(group,layer,*fallback,layer['boxId']+' formula compatibility preview')
                    self.warn(layer,'Formula exported as picture: '+str(error))
                    formula_results.append({'latex':record.get('source',{}).get('latex','') if record else '', 'editableFormula':False,'objectType':'picture','reason':str(error)})

        else: self.image(group,layer)
        self.layers.append({'id':layer['boxId'], 'label':layer.get('label') or layer['boxId'],
                            'kind':kind, 'objects':len(group)-2, 'objectCounts':object_counts(group),
                            **({'textWidthCalibration':calibration} if kind in ('text','geometry') else {}),
                            **({'materialBlocks':materials} if kind=='text' and materials else {}),
                            **({'formulaMaterials':formula_results} if kind in ('text','geometry') and formula_materials else {})})
        if own_group and kind=='text' and materials and len(materials)==len(group)-2:
            self.expose_text_blocks(group)

    def expose_text_blocks(self, group):
        # 仅平移时可以把块直接放入幻灯片，省去先进入图层组的操作。
        xf=group.find('p:grpSpPr/a:xfrm',NS)
        if xf.find('a:ext',NS).attrib != xf.find('a:chExt',NS).attrib:
            return
        offset,origin=xf.find('a:off',NS),xf.find('a:chOff',NS)
        if group.find('mc:AlternateContent', NS) is not None:
            return
        self.tree.remove(group)
        for shape in list(group)[2:]:
            pos=shape.find('p:spPr/a:xfrm/a:off',NS)
            for axis in ('x','y'):
                pos.set(axis,str(int(pos.get(axis))+int(offset.get(axis))-int(origin.get(axis))))
            self.tree.append(shape)

    def build(self):
        if self.scene.get('status', 'success') != 'success':
            self.warnings.append({'layer':None, 'message':'Source scene is incomplete; only successfully reconstructed layers are exported'})
        ordered=sorted(self.scene['layers'], key=lambda layer:(layer['z_index'],layer['boxId']))
        visible=[layer['boxId'] for layer in ordered if layer.get('editor',{}).get('visible',True)]
        membership={}; parents={}
        for spec in self.scene.get('groups',[]):
            ids=[lid for lid in spec['layers'] if lid in visible]
            positions=sorted(visible.index(lid) for lid in ids)
            if len(ids)<2: continue
            if positions!=list(range(positions[0],positions[-1]+1)):
                self.warnings.append({'layer':None,'message':'组合 '+spec.get('label',spec['id'])+' 的层序已交错，按当前遮挡顺序逐层导出'})
                continue
            for lid in ids: membership[lid]=spec
        for layer in ordered:
            if not layer.get('editor', {}).get('visible', True):
                continue
            try:
                spec=membership.get(layer['boxId'])
                parent=None
                if spec:
                    parent=parents.get(spec['id'])
                    if parent is None:
                        parent=node('p:grpSp',self.tree);self.identity(parent,spec.get('label',spec['id']),'grpSp')
                        frames=[]
                        for member in ordered:
                            if member['boxId'] not in spec['layers'] or member['boxId'] not in visible: continue
                            placement=member.get('placement') or member['crop'];size=member.get('editor') or {**member['crop'],**placement}
                            x=placement['x']*self.scale+self.offset[0];y=placement['y']*self.scale+self.offset[1]
                            frames.append((x,y,x+size['width']*self.scale,y+size['height']*self.scale))
                        left=min(f[0] for f in frames);top=min(f[1] for f in frames)
                        width=max(f[2] for f in frames)-left;height=max(f[3] for f in frames)-top
                        prop=node('p:grpSpPr',parent);tr=self.xfrm(prop,left,top,width,height)
                        node('a:chOff',tr,x=emu(left),y=emu(top));node('a:chExt',tr,cx=emu(width),cy=emu(height))
                        parents[spec['id']]=parent
                before=set(self.tree)
                self.build_layer(layer,allow_slide_background=spec is None and layer['boxId']==visible[0])
                if parent is not None:
                    for child in list(self.tree):
                        if child not in before:
                            self.tree.remove(child);parent.append(child)
            except Exception as error:
                raise PptxExportError(self.slide_number, self.scene, layer, error) from error
        return xml(self.root), xml(self.rels)


def export_pptx(run, destination, drafts=None, font_strategy='common', texture_text='native', fonts_dir=None):
    if texture_text not in ('native','appearance','effects-appearance'):
        raise ValueError('Unsupported texture text mode')
    try:
        from .runtime_metadata import record, run_root, refresh
    except ImportError:
        from runtime_metadata import record, run_root, refresh
    try:
        with record('stage', 'pptx_export', root=str(run_root(run)), generation=Path(run).name):
            return _export_pptx(run, destination, drafts, font_strategy, texture_text, fonts_dir)
    finally:
        refresh(run)


def _export_pptx(run, destination, drafts=None, font_strategy='common', texture_text='native', fonts_dir=None):
    run, destination = Path(run).resolve(), Path(destination).resolve()
    report_file = destination.with_name(destination.stem+"-report.json")
    if destination.exists() or report_file.exists():
        raise FileExistsError("PPTX exports are immutable; choose a new output path")
    scenes = apply_drafts(run, load_scenes(run), read_drafts(run) if drafts is None else drafts)
    if not scenes: raise ValueError("No scenes to export")
    canvas = scenes[0]["canvas"]
    # A PPTX has a single page size. Fit differing image proportions uniformly
    # on this canvas; each source image retains its own proportions.
    if any(not isinstance(value,(int,float)) or not math.isfinite(value) or value<=0
           for scene in scenes for value in (scene["canvas"]["width"],scene["canvas"]["height"])):
        raise ValueError("PPTX canvases require positive finite dimensions")
    # ST_SlideSizeCoordinate permits 1..56 inches. Upscale tiny canvases,
    # downscale large ones, and pad exceptionally narrow source images.
    scale = min(5000/max(canvas["width"],canvas["height"]), max(1,96/min(canvas["width"],canvas["height"])))
    width,height = max(96,canvas["width"]*scale),max(96,canvas["height"]*scale)
    media = {}; slides = []; report = {"version":1,"textureTextMode":texture_text,"slideSize":{"width":width,"height":height},"slides":[],"warnings":[]}
    # 可变字体先裁到全稿字符上界，再实例化；嵌入时按实际字面收紧。
    characters = set()
    if font_strategy != 'full':
        for slide_number, scene in enumerate(scenes, 1):
            for layer in scene['layers']:
                item = layer.get('editor') or {}
                if not item.get('visible', True) or layer.get('editableKind') not in ('geometry','text','content'):
                    continue
                try:
                    texts = item.get('text')
                    if texts is None:
                        texts = (getattr(node, field) for node, field in text_slots(svg_root(run, layer)))
                    for value in texts:
                        characters.update(map(ord, value or ''))
                except (OSError, ValueError, ET.ParseError) as error:
                    raise PptxExportError(slide_number, scene, layer, error) from error
    # 字体库用于查找可变字体对应的官方静态字重；未指定时沿用重建时的 FONTS_DIR。
    embedded_fonts = FontEmbedding(font_strategy, characters, fonts_dir or os.environ.get('FONTS_DIR'))
    for slide_number, scene in enumerate(scenes, 1):
        slide = Slide(run,scene,width,height,media,embedded_fonts=embedded_fonts,slide_number=slide_number,texture_text=texture_text)
        slides.append(slide.build())
        record = {"sample_id":scene["sample_id"],"dataset":scene["dataset"],"canvas":scene["canvas"],"layers":slide.layers,
                  "fonts":sorted(slide.fonts),"scale":slide.scale,"offset":slide.offset,"warnings":slide.warnings,
                  "objectCounts":object_counts(slide.tree)}
        report["slides"].append(record)
        report["warnings"].extend({"slide":len(slides),**w} for w in slide.warnings)
    report['summary'] = {'slides':len(slides), 'layers':sum(len(slide['layers']) for slide in report['slides'])}
    report['summary']['hiddenLayers'] = sum(len(scene['layers']) for scene in scenes)-report['summary']['layers']
    report['summary'].update({kind:sum(slide['objectCounts'][kind] for slide in report['slides'])
                              for kind in ('textboxes', 'shapes', 'images', 'imageFilledShapes')})
    report['fonts'] = sorted({font for slide in report['slides'] for font in slide['fonts']})
    report["fontPolicy"] = "Official family names are retained. Each family embeds static regular/bold faces: an official static file from the font library when available, otherwise the official variable font instanced at wght 400/700 (fontEmbedding.fonts[].weightFace). No synthetic outline transformation, WordArt normalization or layout-feature font rewriting is performed. Character subsetting follows the selected strategy. Weights other than 400/700, shear and glyph scaling are reported."
    with ZipFile(Path(__file__).with_name("pptx-template.pptx")) as template:
        parts = {name:template.read(name) for name in template.namelist() if not name.startswith(("ppt/slides/","ppt/notesSlides/"))}
    content = ET.fromstring(parts["[Content_Types].xml"])
    for entry in list(content):
        if entry.get("PartName","").startswith(("/ppt/slides/","/ppt/notesSlides/")): content.remove(entry)
    if not any(e.get("Extension")=="png" for e in content): node("ct:Default",content,Extension="png",ContentType="image/png")
    presentation = ET.fromstring(parts["ppt/presentation.xml"])
    slide_ids = presentation.find("p:sldIdLst",NS); slide_ids.clear()
    size = presentation.find("p:sldSz",NS); size.set("cx",str(emu(width))); size.set("cy",str(emu(height)))
    relationships = ET.fromstring(parts["ppt/_rels/presentation.xml.rels"])
    for rel in list(relationships):
        if rel.get("Type")==NS["r"]+"/slide": relationships.remove(rel)
    for number,(slide,rels) in enumerate(slides,1):
        rid = "layerSlide"+str(number)
        node("p:sldId",slide_ids,id=255+number,**{f'{{{NS["r"]}}}id':rid})
        node("rel:Relationship",relationships,Id=rid,Type=NS["r"]+"/slide",Target=f"/ppt/slides/slide{number}.xml")
        node("ct:Override",content,PartName=f"/ppt/slides/slide{number}.xml",ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml")
        parts[f"ppt/slides/slide{number}.xml"] = slide; parts[f"ppt/slides/_rels/slide{number}.xml.rels"] = rels
    assets, font_warnings = embedded_fonts.write(parts,presentation,relationships,content)
    embedded = sum(asset["status"] == "embedded" for asset in assets)
    font_status = "not_required" if not assets else "embedded" if embedded == len(assets) else "partial" if embedded else "not_embedded"
    report["fontEmbedding"] = {"status":font_status, "strategy":font_strategy, "fonts":assets}
    for warning in font_warnings:
        report["slides"][warning["slide"]-1]["warnings"].append({k:v for k,v in warning.items() if k!="slide"})
    report["warnings"].extend(font_warnings)
    report['fontsEmbedded'] = font_status == 'embedded'
    report['issues'] = export_issues(report, scenes)
    report['feedback'] = [issue['message'] for issue in report['issues']]
    report["status"] = "needs_attention" if report["warnings"] else "completed"
    parts["[Content_Types].xml"] = xml(content); parts["ppt/presentation.xml"] = xml(presentation)
    parts["ppt/_rels/presentation.xml.rels"] = xml(relationships)
    app = ET.fromstring(parts["docProps/app.xml"])
    app_ns = {"ep":"http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"}
    for key,value in (("Slides",len(slides)),("Notes",0)):
        element = app.find("ep:"+key,app_ns)
        if element is not None: element.text = str(value)
    parts["docProps/app.xml"] = xml(app)
    for name,data in media.values(): parts["ppt/media/"+name] = data
    destination.parent.mkdir(parents=True,exist_ok=True)
    with ZipFile(destination,"x",ZIP_DEFLATED,compresslevel=6) as package:
        for name,data in parts.items(): package.writestr(name,data)
    report_file.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n")
    return {"pptx":str(destination),"pptxReport":str(report_file),"pptxStatus":report["status"],"slides":len(slides)}


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('run')
    parser.add_argument('destination')
    parser.add_argument('--texture-text', choices=('native','appearance','effects-appearance'), default='native')
    parser.add_argument('--pptx-fonts', choices=('full','common','used'), default='common')
    parser.add_argument('--fonts-dir')
    args = parser.parse_args()
    print(json.dumps(export_pptx(args.run,args.destination,font_strategy=args.pptx_fonts,texture_text=args.texture_text,fonts_dir=args.fonts_dir),ensure_ascii=False))
