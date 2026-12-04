"""将受限图形 SVG 转为原生 PPT 路径；不能等价表达的部件单独保留图片。"""
import copy
import itertools
import math
import os
import re
import subprocess
import xml.etree.ElementTree as ET
from functools import lru_cache
from pathlib import Path

import pathops
from fontTools.pens.recordingPen import RecordingPen
from fontTools.pens.basePen import BasePen
from PIL import ImageColor

if __package__:
    from .pptx_export import IDENTITY, NS, NUMBER, emu, multiply, node, path_xml, point, svg_paths, transform
    from .vector_asset import graphic_filter
else:
    from pptx_export import IDENTITY, NS, NUMBER, emu, multiply, node, path_xml, point, svg_paths, transform
    from vector_asset import graphic_filter

SVG = 'http://www.w3.org/2000/svg'
DRAW = {'path', 'rect', 'circle', 'ellipse', 'line', 'polyline', 'polygon'}
INHERITED = {'fill', 'stroke', 'fill-opacity', 'stroke-opacity', 'fill-rule', 'clip-rule',
             'stroke-width', 'stroke-linecap', 'stroke-linejoin', 'stroke-miterlimit',
             'stroke-dasharray', 'stroke-dashoffset', 'paint-order'}


class UnsupportedGraphic(ValueError):
    pass


def solid_regions(paints, area, limit=96):
    """按绘制顺序分割纯色交叠区域，先合成颜色，再由调用者施加整体透明度。"""
    regions = []
    for path, color in paints:
        path = pathops.op(path, area, pathops.PathOp.INTERSECTION)
        if not list(path.verbs) or color[3] == 0: continue
        remaining, updated = path, []
        for previous, old_color in regions:
            rest = pathops.op(previous, path, pathops.PathOp.DIFFERENCE)
            common = pathops.op(previous, path, pathops.PathOp.INTERSECTION)
            if list(rest.verbs): updated.append((rest, old_color))
            if list(common.verbs):
                alpha = color[3]+old_color[3]*(1-color[3])
                mixed = tuple((color[i]*color[3]+old_color[i]*old_color[3]*(1-color[3]))/alpha for i in range(3))+(alpha,)
                updated.append((common, mixed))
            remaining = pathops.op(remaining, previous, pathops.PathOp.DIFFERENCE)
        if list(remaining.verbs): updated.append((remaining, color))
        if len(updated) > limit:
            raise UnsupportedGraphic('solid compositing exceeds the editable region budget')
        regions = updated
    return regions


def without_filter(element):
    body = copy.deepcopy(element)
    body.attrib.pop('filter', None)
    if 'style' in body.attrib:
        body.set('style', ';'.join(part for part in body.get('style').split(';')
                                  if part.split(':', 1)[0].strip() != 'filter'))
    return body


def render_svg(root, folder=None):
    if folder:
        import base64
        if __package__:
            from .texture_asset import read_tile
        else:
            from texture_asset import read_tile
        for image in root.findall('.//{*}pattern/{*}image'):
            image.set('href','data:image/png;base64,'+base64.b64encode(read_tile(folder,image.get('href',''))).decode())
    ET.register_namespace('', SVG)
    return subprocess.run([os.environ.get('LAYER_VECTOR_NODE', 'node'), str(Path(__file__).with_name('vector-render.mjs')), '-', '-'],
                          input=ET.tostring(root), stdout=subprocess.PIPE, check=True).stdout


# Mac PowerPoint 标定（2026-11-27，用户导出的标定页逐像素拟合）：
# 阴影 outerShdw 是对形状 alpha 的高斯模糊，σ = 0.33 × blurRad，强度随填充透明度减弱，透过半透明填充可见，与 SVG 光晕同构；
# 外发光 a:glow 为轮廓外扩 0.44 × rad 后按 σ = 0.17 × rad 羽化，细线与半透明填充上都是满强度，不随源 alpha 减弱。
POWERPOINT_SHADOW_SIGMA = .33
POWERPOINT_GLOW_SPREAD, POWERPOINT_GLOW_SOFT = .44, .17
# 椭圆上的径向渐变：'preset' 预设椭圆形状 + 沿形状渐变（第十一轮 PowerPoint 形状正确，选定）；'custom' 自定义路径
# （第十轮：PowerPoint 画成偏大的正圆）；'rings' 互不重叠的半透明色环（有环缝，未选）。
ELLIPSE_GRADIENT = 'preset'
# 组合光效：'shadow' 双光晕时较宽者用零距离阴影（轮廓直接模糊，细线随线宽变淡，第十一轮 PowerPoint 最接近，选定），
# 较窄者用外发光；'glow' 较宽者用外发光（细线上偏糊偏大）。
# LIGHTS_BAKE 把内部光晕合成进半透明填充；第十一轮实测 PowerPoint 光效会透过半透明填充，合成后重复计入偏亮，默认关闭。
LIGHTS_HALO = 'shadow'
LIGHTS_BAKE = False


def over(top, bottom):
    # 预乘前的 (r, g, b, a) 叠加，颜色 0–255、alpha 0–1。
    alpha = top[3]+bottom[3]*(1-top[3])
    if alpha <= 0: return (0, 0, 0, 0)
    return tuple((top[i]*top[3]+bottom[i]*bottom[3]*(1-top[3]))/alpha for i in range(3))+(alpha,)


def baked(color, branches):
    # 半透明填充内部远离边缘处，SVG 光晕层的 alpha 约等于源 alpha × 泛光不透明度，按合并顺序叠在填充下方。
    under = (0, 0, 0, 0)
    for branch in branches:
        under = over(tuple(int(branch['color'][i:i+2], 16) for i in (1, 3, 5))+(branch['opacity']*color[3],), under)
    return over(color, under)


def halo_blur(sigma, dx=0, dy=0):
    # SVG 高斯 σ 换算为 PowerPoint 阴影 blurRad；投影与零距离光晕同一换算。
    return sigma/POWERPOINT_SHADOW_SIGMA


@lru_cache(maxsize=256)
def powerpoint_glow_fit(thickness):
    # 以 PowerPoint 实测外发光轮廓拟合 SVG 高斯光晕：thickness 为源线宽与 σ 之比（inf 为大面积边缘），
    # 返回 (半径/σ, 强度系数)。细线上的 SVG 光晕峰值随线宽变淡，外发光不会，只能靠降低强度、收窄半径逼近。
    phi = lambda t: .5*math.erfc(-t/math.sqrt(2))
    distances = [i/16 for i in range(65)]
    if math.isinf(thickness):
        target = [1-phi(d) for d in distances]
    else:
        target = [phi(d+thickness)-phi(d) for d in distances]
    best = None
    for step in range(4, 161):
        radius = step/16
        profile = [1-phi((d-POWERPOINT_GLOW_SPREAD*radius)/(POWERPOINT_GLOW_SOFT*radius)) for d in distances]
        alpha = min(1, max(0, sum(a*b for a, b in zip(profile, target))/sum(a*a for a in profile)))
        error = sum((alpha*a-b)**2 for a, b in zip(profile, target))
        if best is None or error < best[0]:
            best = error, radius, alpha
    return best[1:]


@lru_cache(maxsize=1)
def gaussian_glow_fit():
    """按直边外侧的高斯尾部拟合原生膨胀+三角模糊轮廓，不固化案例半径/强度。"""
    samples = [i/64 for i in range(257)]
    target = [.5*math.erfc(x/math.sqrt(2)) for x in samples]
    best = None
    for step in range(32, 257):
        radius = step/64
        profile = []
        for x in samples:
            t = x/radius
            profile.append(1-2*t*t if t < .5 else 2*(1-t)**2 if t < 1 else 0)
        alpha = sum(a*b for a, b in zip(profile, target))/sum(a*a for a in profile)
        error = sum((alpha*a-b)**2 for a, b in zip(profile, target))
        if best is None or error < best[0]:
            best = error, radius, alpha
    return best[1:]


class NativePathPen(BasePen):
    """展开连续二次曲线及隐式闭合点，避免将 TrueType 风格的 None 写进 PPT 路径。"""
    def __init__(self):
        super().__init__(); self.recording = RecordingPen()
    def _moveTo(self, p): self.recording.moveTo(p)
    def _lineTo(self, p): self.recording.lineTo(p)
    def _curveToOne(self, a, b, c): self.recording.curveTo(a,b,c)
    def _qCurveToOne(self, a, b): self.recording.qCurveTo(a,b)
    def _closePath(self): self.recording.closePath()
    def _endPath(self): self.recording.endPath()


def local(element):
    return element.tag.rsplit('}', 1)[-1]


def attributes(element):
    result = dict(element.attrib)
    result.update(item.strip().split(':', 1) for item in element.get('style', '').split(';') if ':' in item)
    return {k.strip(): v.strip() for k, v in result.items()}


def style_for(element, parent):
    own = attributes(element)
    return {**{k: v for k, v in parent.items() if k in INHERITED},
            **{k: v for k, v in own.items() if v != 'inherit'}}


def fraction(value):
    return float(value[:-1])/100 if str(value).endswith('%') else float(value)


def length(value, basis):
    value = str(value).strip()
    match = re.fullmatch(r'('+NUMBER+r')(%|px|pt|pc|in|cm|mm)?', value)
    if not match:
        raise UnsupportedGraphic('relative or automatic SVG length')
    return float(match[1])*{'%': basis/100, 'px': 1, 'pt': 96/72, 'pc': 16,
                            'in': 96, 'cm': 96/2.54, 'mm': 96/25.4, None: 1}[match[2]]


def affine(value):
    value = value or ''
    if value == 'none': return IDENTITY
    def skew(match):
        axis, angle = match.groups()
        tangent = math.tan(math.radians(float(angle)))
        return f'matrix(1 {tangent if axis == "Y" else 0} {tangent if axis == "X" else 0} 1 0 0)'
    return transform(re.sub(r'skew([XY])\s*\(\s*('+NUMBER+r')\s*\)', skew, value))


def inverse(matrix):
    a, b, c, d, e, f = matrix
    det = a*d-b*c
    if abs(det) < 1e-12: raise UnsupportedGraphic('degenerate graphic transform')
    return d/det, -b/det, -c/det, a/det, (c*f-d*e)/det, (b*e-a*f)/det


def path_for(element, style, viewport):
    element = copy.deepcopy(element)
    for key in ('x', 'y', 'x1', 'y1', 'x2', 'y2', 'cx', 'cy', 'r', 'rx', 'ry', 'width', 'height'):
        if key in element.attrib:
            basis = viewport[0] if key in ('x', 'x1', 'x2', 'cx', 'rx', 'width') else viewport[1]
            if key == 'r': basis = math.hypot(*viewport)/math.sqrt(2)
            element.set(key, str(length(element.get(key), basis)))
    result = pathops.Path(fillType=pathops.FillType.EVEN_ODD if style.get('fill-rule') == 'evenodd' else pathops.FillType.WINDING)
    pen = result.getPen()
    for operation, args in svg_paths(element): getattr(pen, operation)(*args)
    return result


def turned(angle, pivot):
    cos, sin = math.cos(angle), math.sin(angle)
    return (cos, sin, -sin, cos, pivot[0]-cos*pivot[0]+sin*pivot[1], pivot[1]-sin*pivot[0]-cos*pivot[1])


def rectangle(x, y, width, height):
    p = pathops.Path()
    p.moveTo(x, y); p.lineTo(x+width, y); p.lineTo(x+width, y+height); p.lineTo(x, y+height); p.close()
    return p


def stroke_path(path, style, viewport, matrix):
    basis = math.hypot(*viewport)/math.sqrt(2)
    dash = style.get('stroke-dasharray', 'none')
    values = [length(v, basis) for v in re.split(r'[ ,]+', dash.strip())] if dash != 'none' else None
    if values and len(values) % 2: values *= 2
    if values and not sum(values): values = None
    outlined = pathops.Path(path)
    outlined.stroke(length(style.get('stroke-width', 1), basis),
                    {'round':pathops.LineCap.ROUND_CAP,'square':pathops.LineCap.SQUARE_CAP}.get(style.get('stroke-linecap'),pathops.LineCap.BUTT_CAP),
                    {'round':pathops.LineJoin.ROUND_JOIN,'bevel':pathops.LineJoin.BEVEL_JOIN}.get(style.get('stroke-linejoin'),pathops.LineJoin.MITER_JOIN),
                    float(style.get('stroke-miterlimit',4)), values, length(style.get('stroke-dashoffset',0), basis))
    a,b,c,d,_,_ = matrix
    outlined.convertConicsToQuads(.01/max(math.hypot(a,b),math.hypot(c,d),1))
    return outlined.transform(*matrix)


def rgba_for(value):
    if value == 'transparent': return (0,0,0,0)
    try:
        return ImageColor.getcolor(value, 'RGBA')
    except ValueError as error:
        raise UnsupportedGraphic('SVG colour requires the source renderer') from error


def stops_for(gradient, opacity):
    stops = []
    for child in gradient:
        if local(child) != 'stop': continue
        attrs = attributes(child)
        offset = min(1, max(stops[-1][0] if stops else 0, fraction(attrs.get('offset', 0))))
        rgba = rgba_for(attrs.get('stop-color', 'black'))
        stops.append((offset, (*rgba[:3], rgba[3]/255*fraction(attrs.get('stop-opacity', 1))*opacity)))
    return stops


def sample(stops, t):
    if t < stops[0][0]: return stops[0][1]
    for (a, ca), (b, cb) in zip(stops, stops[1:]):
        if a <= t < b:
            u = (t-a)/(b-a)
            return tuple(x+(y-x)*u for x, y in zip(ca, cb))
    return stops[-1][1]


def native_stops(parent, stops):
    items = node('a:gsLst', parent)
    for offset, rgba in stops:
        stop = node('a:gs', items, pos=round(max(0, min(1, offset))*100000))
        clr = node('a:srgbClr', stop, val=''.join(f'{round(c):02X}' for c in rgba[:3]))
        if rgba[3] < 1: node('a:alpha', clr, val=round(max(0, rgba[3])*100000))


def alpha_compatible_stops(stops):
    result = [stops[0]]
    for (a, ca), (b, cb) in zip(stops, stops[1:]):
        # 限制预乘与独立颜色插值的合成差异；相同位置的硬边保持原顺序。
        error = max(abs(cb[i]-ca[i]) for i in range(3))*abs(cb[3]-ca[3])/4
        count = max(1, math.ceil(math.sqrt(error/.5))) if b > a else 1
        if len(result)+count > 512:
            raise UnsupportedGraphic('gradient exceeds the editable alpha stop budget')
        for index in range(1, count+1):
            u = index/count
            result.append((b, cb) if index == count else
                          (a+(b-a)*u, tuple(x+(y-x)*u for x, y in zip(ca, cb))))
    return result


def circular_radial_stops(stops, center, rx, ry, bounds):
    x, y, right, bottom = bounds
    width, height = right-x, bottom-y
    if min(width, height, rx, ry) <= 0 or not all(math.isclose(a, b, rel_tol=1e-6, abs_tol=1e-6) for a, b in
               [(width, height), (rx, ry), (center[0]-x, width/2), (center[1]-y, height/2)]):
        return None
    # 以原生填充包围框为平铺区域，把 SVG 半径换算为对角线半径下的 stop 位置。
    return scaled_stops(stops, rx/(math.hypot(width, height)/2))


def elliptical_shape_stops(stops, center, rx, ry, bounds):
    # 椭圆形状上与外框同心、同比例的椭圆渐变：沿形状渐变（path="shape"）的等值线是缩小的同形椭圆，
    # 色标位置 1 对应形状轮廓，只需按渐变半径与轮廓半径之比换算（2026-11-26 第九轮：圆形路径在非正方形框里画正圆）。
    x, y, right, bottom = bounds
    width, height = right-x, bottom-y
    if min(width, height, rx, ry) <= 0 or not all(math.isclose(a, b, rel_tol=1e-6, abs_tol=1e-6) for a, b in
               [(rx/width, ry/height), (center[0]-x, width/2), (center[1]-y, height/2)]):
        return None
    return scaled_stops(stops, rx/(width/2))


def scaled_stops(stops, scale):
    mapped = [(t*scale, color) for t, color in stops if t*scale <= 1]
    if not mapped or mapped[0][0] > 0: mapped.insert(0, (0, sample(stops, 0)))
    if mapped[-1][0] < 1: mapped.append((1, sample(stops, 1/scale)))
    return alpha_compatible_stops(mapped)


def spread_stops(stops, low, high, spread):
    if spread == 'pad': return stops
    if spread not in ('repeat', 'reflect'):
        raise UnsupportedGraphic('unsupported gradient spread method')
    base = [(0, stops[0][1]), *stops, (1, stops[-1][1])]
    first, last = math.floor(low), math.ceil(high)
    if (last-first)*len(base) > 512:
        raise UnsupportedGraphic('repeating gradient exceeds the editable stop budget')
    expanded = []
    for cycle in range(first, last):
        items = [(1-t, color) for t, color in reversed(base)] if spread == 'reflect' and cycle % 2 else base
        expanded.extend((cycle+t, color) for t, color in items)
    return expanded


def linear_fill(stops, start, end, mapping, bounds, spread='pad'):
    x, y, right, bottom = bounds
    native = node('a:gradFill', rotWithShape=1)
    dx, dy = end[0]-start[0], end[1]-start[1]
    norm = dx*dx+dy*dy
    if norm < 1e-12:
        fill = node('a:solidFill'); clr = node('a:srgbClr', fill, val=''.join(f'{round(c):02X}' for c in stops[-1][1][:3]))
        node('a:alpha', clr, val=round(stops[-1][1][3]*100000)); return fill
    inv = inverse(mapping)
    nx, ny = (dx*inv[0]+dy*inv[1])/norm, (dx*inv[2]+dy*inv[3])/norm
    constant = (dx*(inv[4]-start[0])+dy*(inv[5]-start[1]))/norm
    positions = [nx*px+ny*py+constant for px in (x, right) for py in (y, bottom)]
    low, high = min(positions), max(positions)
    if high-low < 1e-12: raise UnsupportedGraphic('degenerate gradient range')
    stops = spread_stops(stops, low, high, spread)
    mapped = [(0, sample(stops, low))]
    mapped.extend(((t-low)/(high-low), rgba) for t, rgba in stops if low <= t <= high)
    mapped.append((1, sample(stops, high)))
    native_stops(native, mapped)
    node('a:lin', native, ang=round(math.degrees(math.atan2(ny, nx)) % 360*60000), scaled=0)
    return native


def gradient_coordinates(attrs, viewport, source_bounds, matrix):
    gx, gy = viewport
    gr, base = math.hypot(*viewport)/math.sqrt(2), IDENTITY
    if attrs.get('gradientUnits', 'objectBoundingBox') != 'userSpaceOnUse':
        x0, y0, x1, y1 = source_bounds
        base = (x1-x0, 0, 0, y1-y0, x0, y0); gx = gy = gr = 1
    return multiply(matrix, multiply(base, affine(attrs.get('gradientTransform')))), gx, gy, gr


def color_bands(stops, high, radius_px=math.inf):
    positions = sorted({0, high, *(t for t, _ in stops if 0 < t < high)})
    result = []
    for low, upper in zip(positions, positions[1:]):
        # 硬边两侧分别取色；不跨越相同 offset 的颜色跳变插值。
        left = sample(stops, low)
        right = next((color for t, color in stops if t == upper), sample(stops, upper))
        # 相邻色带最多差 4 级；窄于 2 个源像素的色带看不出台阶，不再细分，控制小图形的对象数。
        count = max(1, math.ceil(min(max(max(abs(a-b) for a, b in zip(left[:3], right[:3])), abs(left[3]-right[3])*255)/4,
                                     (upper-low)*radius_px/2)))
        if len(result)+count > 512:
            raise UnsupportedGraphic('radial gradient exceeds the editable band budget')
        for index in range(count):
            end = low+(upper-low)*(index+1)/count
            color = sample(stops, low+(upper-low)*(index+.5)/count)
            result.append((end, color))
    return result


def nested_discs(bands, tolerance=3):
    # 半透明色带改为由外向内层层叠加的圆盘（无环缝）：求每个圆盘的颜色与 alpha，使叠加结果等于各带目标色。
    # 圆盘 k 叠在 k+1…n-1 之上；按已实际达到的下层颜色逐带反解，颜色超出色域时截断，
    # 截断后各带与目标的最大偏差超过 tolerance（0–255）或 alpha 由外向内减小时无解，调用方维持原写法。
    # 第十五轮 PowerPoint：容差 10 时 C08 底板整体偏红 6–9，比原写法更差，容差收紧到 3；色环有环缝（第十一轮），不作退路。
    discs = [None]*len(bands)
    discs[-1] = bands[-1]
    achieved = bands[-1][1]
    for index in range(len(bands)-2, -1, -1):
        end, target = bands[index]
        under = achieved
        if target[3] < under[3]-1e-6:
            return None
        alpha = 1 if under[3] >= 1-1e-9 else max(0, (target[3]-under[3])/(1-under[3]))
        if alpha < 1e-6:
            color = under[:3]
        else:
            color = tuple((target[i]*target[3]-under[i]*under[3]*(1-alpha))/alpha for i in range(3))
        disc = tuple(min(255, max(0, c)) for c in color)+(alpha,)
        achieved = over(disc, under)
        if max(max(abs(a-b) for a, b in zip(achieved[:3], target[:3])), abs(achieved[3]-target[3])*255) > tolerance:
            return None
        discs[index] = (end, disc)
    return discs


def gradient_circle(cx, cy, radius, mapping):
    # 直接生成三次圆弧，避开当前 pathops 对部分 conic 控制点的退化。
    count = 8
    extent = radius*math.hypot(*mapping[:4])
    while .00056*extent/(count/4)**6 > .005:
        count *= 2
        if count > 64: raise UnsupportedGraphic('radial circle exceeds the curve precision budget')
    p = pathops.Path(); p.moveTo(1, 0)
    step = 2*math.pi/count; k = 4/3*math.tan(step/4)
    for index in range(count):
        a, b = index*step, (index+1)*step
        p.cubicTo(math.cos(a)-k*math.sin(a), math.sin(a)+k*math.cos(a),
                  math.cos(b)+k*math.sin(b), math.sin(b)-k*math.cos(b), math.cos(b), math.sin(b))
    p.close()
    return p.transform(*multiply(mapping, (radius,0,0,radius,cx,cy)))


def radial_position(point_xy, center, focus, radius):
    dx, dy = center[0]-focus[0], center[1]-focus[1]
    norm = radius*radius-dx*dx-dy*dy
    if norm <= 1e-12*radius*radius:
        raise UnsupportedGraphic('radial focal point must be strictly inside the end circle')
    qx, qy = point_xy[0]-focus[0], point_xy[1]-focus[1]
    distance = qx*qx+qy*qy; dot = qx*dx+qy*dy
    root = math.sqrt(dot*dot+norm*distance)
    if not distance: return 0
    return distance/(root+dot) if dot >= 0 else (root-dot)/norm


class GraphicExporter:
    def __init__(self, slide, group, layer, root):
        self.slide, self.group, self.layer, self.root = slide, group, layer, root
        self.viewport = (length(root.get('width', layer['crop']['width']), layer['crop']['width']),
                         length(root.get('height', layer['crop']['height']), layer['crop']['height']))
        self.resources = {el.get('id'): el for el in root.iter() if el.get('id')}
        self.parts = []
        # 图层组合按 ext/chExt 缩放子形状几何，PowerPoint 不缩放阴影、发光等效果的尺寸与线宽（第十一、十三轮 Mac PowerPoint 实测），
        # 效果半径、距离与线宽按图层组合的缩放换算到幻灯片尺寸。
        size = layer.get('editor') or {**layer['crop'], **(layer.get('placement') or {})}
        self.effect_scale = slide.scale*size['width']/layer['crop']['width']

    def resource(self, value):
        match = re.fullmatch(r'''url\(\s*(['"]?)#([\w.-]+)\1\s*\)''', value)
        if not match or match[2] not in self.resources: raise UnsupportedGraphic('unresolved SVG paint or clip reference')
        return self.resources[match[2]]

    def paint(self, value, opacity, source_bounds, matrix, bounds, *, is_stroke=False, ellipse=False, rotated=False):
        if not value.startswith('url('):
            if value == 'none': return node('a:noFill')
            rgba = rgba_for(value)
            fill = node('a:solidFill'); clr = node('a:srgbClr', fill, val=''.join(f'{c:02X}' for c in rgba[:3]))
            alpha = min(1, max(0, opacity*rgba[3]/255))
            if alpha < 1: node('a:alpha', clr, val=round(alpha*100000))
            return fill
        gradient = self.resource(value)
        if local(gradient) == 'pattern':
            mapped = gradient.get('data-material')=='masked-texture-v1'
            if mapped:
                if __package__:
                    from .pptx_export import transform as svg_transform
                else:
                    from pptx_export import transform as svg_transform
                matrix = multiply(matrix,svg_transform(gradient.get('patternTransform')))
            a,b,c,d,tx,ty = matrix
            if abs(b)>1e-6 or abs(c)>1e-6 or a<=0 or d<=0:
                raise UnsupportedGraphic('transformed material tile requires isolated rendering')
            offset=((tx-bounds[0]) % (a*float(gradient.get('width'))),
                    (ty-bounds[1]) % (d*float(gradient.get('height'))))
            return self.slide.pattern_fill(self.layer, gradient, opacity,(a,d),offset)
        g = attributes(gradient)
        spread = g.get('spreadMethod', 'pad')
        stops = stops_for(gradient, opacity)
        if not stops: return node('a:noFill')
        if len(stops) == 1:
            fill = node('a:solidFill'); clr = node('a:srgbClr', fill, val=''.join(f'{round(c):02X}' for c in stops[0][1][:3]))
            node('a:alpha', clr, val=round(stops[0][1][3]*100000)); return fill
        mapping, gx, gy, gr = gradient_coordinates(g, self.viewport, source_bounds, matrix)
        x, y, right, bottom = bounds; width, height = right-x, bottom-y
        native = node('a:gradFill', rotWithShape=1)
        if local(gradient) == 'linearGradient':
            start = (length(g.get('x1', '0%'), gx), length(g.get('y1', '0%'), gy))
            end = (length(g.get('x2', '100%'), gx), length(g.get('y2', '0%'), gy))
            return linear_fill(stops, start, end, mapping, bounds, spread)
        elif local(gradient) == 'radialGradient':
            if spread != 'pad': raise UnsupportedGraphic('repeating or reflecting radial gradient')
            cx, cy = length(g.get('cx', '50%'), gx), length(g.get('cy', '50%'), gy)
            radius = length(g.get('r', '50%'), gr)
            if length(g.get('fx', g.get('cx', '50%')), gx) != cx or length(g.get('fy', g.get('cy', '50%')), gy) != cy or length(g.get('fr', 0), gr):
                raise UnsupportedGraphic('off-focus radial gradient')
            a, b, c, d, _, _ = mapping
            if abs(a*b+c*d) > 1e-6*max(1, math.hypot(a,c)*math.hypot(b,d)) or radius <= 0:
                raise UnsupportedGraphic('rotated elliptical or degenerate radial gradient')
            center = point(mapping, (cx, cy)); rx, ry = radius*math.hypot(a,c), radius*math.hypot(b,d)
            size = self.layer.get('editor', self.layer['crop'])
            uniform = math.isclose(size['width']/self.viewport[0], size['height']/self.viewport[1], rel_tol=1e-6)
            corrected = circular_radial_stops(stops, center, rx, ry, bounds) if uniform and not is_stroke else None
            shaped = elliptical_shape_stops(stops, center, rx, ry, bounds) if uniform and ellipse and not is_stroke and corrected is None else None
            if shaped is not None:
                native_stops(native, shaped)
                path = node('a:path', native, path='shape')
                node('a:fillToRect', path, l=50000, t=50000, r=50000, b=50000)
                node('a:tileRect', native, l=0, t=0, r=0, b=0)
                return native
            if rotated:
                raise UnsupportedGraphic('rotated elliptical radial gradient is not concentric with its ellipse')
            native_stops(native, corrected if corrected is not None else stops)
            path = node('a:path', native, path='circle')
            node('a:fillToRect', path, l=50000, t=50000, r=50000, b=50000)
            if corrected is not None:
                node('a:tileRect', native, l=0, t=0, r=0, b=0)
            else:
                node('a:tileRect', native, l=round((center[0]-rx-x)/width*100000),
                     t=round((center[1]-ry-y)/height*100000), r=round((right-center[0]-rx)/width*100000),
                     b=round((bottom-center[1]-ry)/height*100000))
        else: raise UnsupportedGraphic('unsupported paint resource')
        return native

    def ellipse_turn(self, paint, source_bounds, matrix):
        # 径向渐变的椭圆主轴与坐标轴不平行时返回主轴角（弧度），否则返回 0。
        if not paint.startswith('url('): return 0
        gradient = self.resource(paint)
        if local(gradient) != 'radialGradient': return 0
        mapping = gradient_coordinates(attributes(gradient), self.viewport, source_bounds, matrix)[0]
        a, b, c, d, _, _ = mapping
        if abs(a*b+c*d) <= 1e-6*max(1, math.hypot(a, c)*math.hypot(b, d)): return 0
        # 线性部分 [[a, c], [b, d]] 把单位圆映成椭圆，长轴方向为 M·Mᵀ 的主特征向量。
        p, q, r = a*a+c*c, a*b+c*d, b*b+d*d
        return .5*math.atan2(2*q, p-r)

    def circular_native(self, gradient, stops, source_bounds, matrix, bounds, ellipse=False):
        # 圆心与形状中心重合的正圆渐变可写成原生圆形渐变并换算色标（用户 2026-11-25 Mac PowerPoint 选定）；
        # 椭圆形状上同心同比例的椭圆渐变写成沿形状渐变。
        attrs = attributes(gradient)
        mapping, gx, gy, gr = gradient_coordinates(attrs, self.viewport, source_bounds, matrix)
        a, b, c, d, _, _ = mapping
        radius = length(attrs.get('r', '50%'), gr)
        if abs(a*b+c*d) > 1e-6*max(1, math.hypot(a, c)*math.hypot(b, d)) or radius <= 0:
            return False
        size = self.layer.get('editor', self.layer['crop'])
        if not math.isclose(size['width']/self.viewport[0], size['height']/self.viewport[1], rel_tol=1e-6):
            return False
        center = point(mapping, (length(attrs.get('cx', '50%'), gx), length(attrs.get('cy', '50%'), gy)))
        rx, ry = radius*math.hypot(a, c), radius*math.hypot(b, d)
        return (circular_radial_stops(stops, center, rx, ry, bounds) is not None or
                (ellipse and elliptical_shape_stops(stops, center, rx, ry, bounds) is not None))

    def needs_radial_bands(self, paint, opacity=1, source_bounds=None, matrix=None, bounds=None, ellipse=False):
        if not paint.startswith('url('): return False
        gradient = self.resource(paint)
        if local(gradient) != 'radialGradient': return False
        attrs = attributes(gradient)
        stops = stops_for(gradient, opacity)
        if len(stops) <= 1: return False
        gx, gy = self.viewport if attrs.get('gradientUnits') == 'userSpaceOnUse' else (1, 1)
        opaque = all(abs(color[3]-1) <= 1e-9 for _, color in stops)
        native = bool(bounds) and self.circular_native(gradient, stops, source_bounds, matrix, bounds, ellipse and ELLIPSE_GRADIENT != 'rings')
        if ellipse and ELLIPSE_GRADIENT == 'rings' and not native:
            return True
        # PowerPoint 的圆形渐变不按 tileRect 定位、在非正方形框里画正圆（第二、九轮实测），不能原生时改用色带；
        # 半透明色带用层叠圆盘，解不出时维持原写法。
        translucent_bands = not opaque and not native and nested_discs(color_bands(stops, 1)) is not None
        return ((not native and (opaque or translucent_bands)) or
                attrs.get('spreadMethod', 'pad') != 'pad' or
                length(attrs.get('fx', attrs.get('cx', '50%')), gx) != length(attrs.get('cx', '50%'), gx) or
                length(attrs.get('fy', attrs.get('cy', '50%')), gy) != length(attrs.get('cy', '50%'), gy) or
                length(attrs.get('fr', 0), 1) != 0)

    def radial_bands(self, element, geometry, paint, opacity, source_bounds, matrix, rings=False):
        gradient = self.resource(paint); attrs = attributes(gradient)
        stops = stops_for(gradient, opacity)
        if not stops: return 0
        translucent = any(abs(color[3]-1) > 1e-9 for _, color in stops)
        mapping, gx, gy, gr = gradient_coordinates(attrs, self.viewport, source_bounds, matrix)
        cx, cy = length(attrs.get('cx', '50%'), gx), length(attrs.get('cy', '50%'), gy)
        radius = length(attrs.get('r', '50%'), gr)
        if radius <= 0: raise UnsupportedGraphic('degenerate radial gradient')
        fx = length(attrs.get('fx', attrs.get('cx', '50%')), gx)
        fy = length(attrs.get('fy', attrs.get('cy', '50%')), gy)
        if length(attrs.get('fr', 0), gr):
            raise UnsupportedGraphic('radial focal circle radius requires the source renderer')
        inv = inverse(mapping); x, y, right, bottom = geometry.bounds
        corners = [point(inv, (px, py)) for px in (x, right) for py in (y, bottom)]
        high = max(radial_position(p, (cx, cy), (fx, fy), radius) for p in corners)
        bands = color_bands(spread_stops(stops, 0, high, attrs.get('spreadMethod', 'pad')), high,
                            radius*max(math.hypot(mapping[0], mapping[1]), math.hypot(mapping[2], mapping[3])))
        if translucent and not rings:
            bands = nested_discs(bands)
            if bands is None:
                raise UnsupportedGraphic('translucent radial bands require isolated compositing')
        prepared, segments = [], 0
        circle = lambda end: gradient_circle(fx+(cx-fx)*end, fy+(cy-fy)*end, radius*end, mapping)
        for index, (end, color) in reversed(list(enumerate(bands))):
            # 圆盘由外向内覆盖，避免相邻环带的抗锯齿缝；半透明时各圆盘颜色已按叠加反解；色环模式互不重叠。
            region = geometry if index == len(bands)-1 else pathops.op(geometry, circle(end), pathops.PathOp.INTERSECTION)
            if rings and index:
                region = pathops.op(region, circle(bands[index-1][0]), pathops.PathOp.DIFFERENCE)
            count = len(list(region.verbs))
            if not count: continue
            segments += count
            if segments > 50000:
                raise UnsupportedGraphic('radial gradient exceeds the editable path budget')
            prepared.append((region, color))
        start = len(self.group)
        for region, color in prepared:
            fill = node('a:solidFill')
            paint_node = node('a:srgbClr', fill, val=''.join(f'{round(c):02X}' for c in color[:3]))
            if color[3] < 1: node('a:alpha', paint_node, val=round(color[3]*100000))
            self.emit(element, region, fill)
        objects = list(self.group)[start:]; del self.group[start:]
        group = node('p:grpSp', self.group)
        self.slide.identity(group, self.layer['boxId']+' / '+element.get('id', local(element))+' [gradient bands]', 'grpSp')
        tr = self.slide.xfrm(node('p:grpSpPr', group), x, y, right-x, bottom-y)
        node('a:chOff', tr, x=emu(x), y=emu(y)); node('a:chExt', tr, cx=emu(right-x), cy=emu(bottom-y))
        group.extend(objects)
        return len(objects)

    def emit(self, element, path, fill, stroke=None, stroke_width=0, style=None, rotation=0, preset=None):
        bounds = path.bounds
        x, y, right, bottom = bounds
        width, height = max(.001, right-x), max(.001, bottom-y)
        shape = node('p:sp', self.group)
        self.slide.identity(shape, self.layer['boxId']+' / '+element.get('id', local(element)))
        prop = node('p:spPr', shape)
        self.slide.xfrm(prop, x, y, width, height, **({'rot': round(rotation % 360*60000)} if rotation else {}))
        if preset:
            # 预设形状保留真正的椭圆，PowerPoint 的沿形状渐变按预设轮廓计算等值线。
            node('a:avLst', node('a:prstGeom', prop, prst=preset))
        else:
            geom = node('a:custGeom', prop)
            for name in ('avLst', 'gdLst', 'ahLst', 'cxnLst'): node('a:'+name, geom)
            node('a:rect', geom, l=0, t=0, r='r', b='b')
            path.convertConicsToQuads(.01)
            pen = NativePathPen(); path.draw(pen)
            if len(pen.recording.value) > 20000:
                raise UnsupportedGraphic('converted path exceeds the editable segment budget')
            path_xml(node('a:pathLst', geom), pen.recording.value, (1,0,0,1,-x,-y), width, height)
        prop.append(fill)
        # 线宽与效果尺寸一样不随图层组合缩放（第十三轮 PowerPoint 截图实测），按组合缩放换算。
        line = node('a:ln', prop, w=max(1, emu(stroke_width*self.effect_scale)), cap={'round':'rnd','square':'sq'}.get((style or {}).get('stroke-linecap'), 'flat'))
        line.append(stroke if stroke is not None else node('a:noFill'))
        if stroke is not None:
            join = (style or {}).get('stroke-linejoin', 'miter')
            node('a:'+join, line, **({'lim': round(float((style or {}).get('stroke-miterlimit', 4))*100000)} if join == 'miter' else {}))

    def geometry(self, element, style, matrix, clip):
        path = path_for(element, style, self.viewport)
        source_bounds = path.bounds
        transformed = path.transform(*matrix)
        fill = style.get('fill', 'black'); stroke = style.get('stroke', 'none')
        width = length(style.get('stroke-width', 1), math.hypot(*self.viewport)/math.sqrt(2))
        if width <= 0: stroke = 'none'
        opacity = fraction(style.get('opacity', 1))
        order = style.get('paint-order', 'normal').split()
        order += [key for key in ('fill', 'stroke') if key not in order]
        stroke_first = order.index('stroke') < order.index('fill') and fill != 'none' and stroke != 'none'
        if opacity < 1 and fill != 'none' and stroke != 'none':
            raise UnsupportedGraphic('combined fill and stroke opacity')
        a,b,c,d,_,_ = matrix
        sx, sy = math.hypot(a,b), math.hypot(c,d)
        bounds = transformed.bounds
        margin = width*math.hypot(a,b,c,d)*max(1.5,float(style.get('stroke-miterlimit',4)))/2 if stroke != 'none' else 0
        visible = rectangle(bounds[0]-margin, bounds[1]-margin, bounds[2]-bounds[0]+2*margin, bounds[3]-bounds[1]+2*margin)
        contained = not list(pathops.op(visible, clip, pathops.PathOp.DIFFERENCE).verbs)
        simple_stroke = (abs(sx-sy) < 1e-6 and abs(a*c+b*d) < 1e-6 and
                         not (style.get('fill-rule') == 'evenodd' and stroke != 'none') and
                         style.get('stroke-dasharray', 'none') == 'none' and not length(style.get('stroke-dashoffset', 0), 1))
        ellipse = local(element) in ('ellipse', 'circle')
        turn = (self.ellipse_turn(fill, source_bounds, matrix)
                if ellipse and contained and simple_stroke and not stroke_first and ELLIPSE_GRADIENT != 'rings' else 0)
        if turn:
            # 椭圆上的渐变主轴倾斜：图形按主轴转正后导出，再用形状旋转转回，渐变随形状一起旋转。
            # PowerPoint 绕形状框中心旋转，所以把转正后的框中心平移到原框中心绕主轴旋转后的位置。
            box = transformed.bounds
            pivot = ((box[0]+box[2])/2, (box[1]+box[3])/2)
            upright = multiply(turned(-turn, pivot), matrix)
            local_box = path.transform(*upright).bounds
            centre = ((local_box[0]+local_box[2])/2, (local_box[1]+local_box[3])/2)
            target = point(turned(turn, pivot), centre)
            matrix = multiply((1, 0, 0, 1, target[0]-centre[0], target[1]-centre[1]), upright)
            transformed = path.transform(*matrix)
        banded = (self.needs_radial_bands(fill, opacity*fraction(style.get('fill-opacity', 1)), source_bounds, matrix,
                                          pathops.simplify(transformed).bounds, ellipse) or
                  self.needs_radial_bands(stroke, opacity*fraction(style.get('stroke-opacity', 1))))
        if turn and banded:
            raise UnsupportedGraphic('rotated elliptical radial gradient needs bands')
        if contained and simple_stroke and not banded and not stroke_first:
            shape_path = pathops.simplify(transformed) if fill != 'none' and style.get('fill-rule') == 'evenodd' else transformed
            bounds = shape_path.bounds
            bounds = (bounds[0],bounds[1],max(bounds[2],bounds[0]+.001),max(bounds[3],bounds[1]+.001))
            fill_xml = self.paint(fill, opacity*fraction(style.get('fill-opacity', 1)), source_bounds, matrix, bounds, ellipse=ellipse, rotated=bool(turn))
            stroke_xml = self.paint(stroke, opacity*fraction(style.get('stroke-opacity', 1)), source_bounds, matrix, bounds, is_stroke=True) if stroke != 'none' else None
            shaped = fill_xml.find('a:path', NS) is not None and fill_xml.find('a:path', NS).get('path') == 'shape'
            self.emit(element, shape_path, fill_xml, stroke_xml, width*sx, style, math.degrees(turn),
                      'ellipse' if shaped and ELLIPSE_GRADIENT == 'preset' and local(element) in ('ellipse', 'circle') else None)
            return {}
        pieces = []
        if fill != 'none':
            pieces.append((pathops.op(transformed, clip, pathops.PathOp.INTERSECTION), fill, fraction(style.get('fill-opacity', 1))))
        if stroke != 'none':
            outlined = stroke_path(path, style, self.viewport, matrix)
            pieces.append((pathops.op(outlined, clip, pathops.PathOp.INTERSECTION), stroke, fraction(style.get('stroke-opacity', 1))))
        if stroke_first: pieces.reverse()
        prepared = []; band_count = 0
        for geometry, paint, alpha in pieces:
            if not list(geometry.verbs): continue
            if self.needs_radial_bands(paint, opacity*alpha, source_bounds, matrix, geometry.bounds, ellipse):
                prepared.append((geometry, paint, opacity*alpha))
            else:
                prepared.append((geometry, self.paint(paint, opacity*alpha, source_bounds, matrix, geometry.bounds), None))
        for geometry, paint, alpha in prepared:
            if alpha is None: self.emit(element, geometry, paint)
            else: band_count += self.radial_bands(element, geometry, paint, alpha, source_bounds, matrix, rings=ellipse and ELLIPSE_GRADIENT == 'rings')
        if band_count:
            self.slide.warn(self.layer, 'Radial gradient approximated by grouped editable vector bands; gradient stop editing is not retained')
            return {'gradientApproximation':'vector-bands', 'gradientBandCount':band_count,
                    'gradientMaxChannelError':2.5, 'curveTolerancePx':.01, 'strokeOutlined':stroke != 'none'}
        return {'strokeOutlined':True, 'curveTolerancePx':.01} if stroke != 'none' else {}

    def clip_path(self, value, matrix):
        resource = self.resource(value)
        if local(resource) != 'clipPath' or resource.get('clipPathUnits', 'userSpaceOnUse') != 'userSpaceOnUse':
            raise UnsupportedGraphic('object-bounding-box clip')
        result = pathops.Path()
        base = multiply(matrix, affine(resource.get('transform')))
        for child in resource:
            if local(child) not in DRAW or child.get('clip-path'):
                raise UnsupportedGraphic('nested clip geometry')
            style = style_for(child, attributes(resource)); style['fill-rule'] = style.get('clip-rule','nonzero')
            path = path_for(child, style, self.viewport).transform(*multiply(base, affine(child.get('transform'))))
            result = pathops.op(result, path, pathops.PathOp.UNION)
        return result

    def disjoint_group(self, element, style, matrix, clip):
        candidates, regions = [], []

        def collect(child, inherited, matrix, clip, alpha):
            tag = local(child)
            if tag in ('defs','title','desc'): return
            own = attributes(child)
            if own.get('filter', 'none') != 'none':
                raise UnsupportedGraphic('group opacity with a filtered child requires isolated compositing')
            if own.get('opacity') == 'inherit' or own.get('clip-path') == 'inherit':
                raise UnsupportedGraphic('inherited group compositing requires the source renderer')
            current = style_for(child, inherited)
            alpha *= min(1, max(0, fraction(current.get('opacity', 1))))
            if not alpha: return
            matrix = multiply(matrix, affine(child.get('transform')))
            if current.get('clip-path','none') != 'none':
                clip = pathops.op(clip, self.clip_path(current['clip-path'], matrix), pathops.PathOp.INTERSECTION)
            if tag in ('svg','g'):
                for item in child: collect(item, current, matrix, clip, alpha)
                return
            if tag not in DRAW: raise UnsupportedGraphic('unsupported graphic element '+tag)
            fill, stroke = current.get('fill','black'), current.get('stroke','none')
            if length(current.get('stroke-width',1),math.hypot(*self.viewport)/math.sqrt(2)) <= 0: stroke = 'none'
            if fill != 'none' and stroke != 'none':
                raise UnsupportedGraphic('group opacity with combined fill and stroke')
            if fill == 'none' and stroke == 'none': return
            path = path_for(child, current, self.viewport)
            painted = stroke_path(path, current, self.viewport, matrix) if stroke != 'none' else path.transform(*matrix)
            painted = pathops.op(painted, clip, pathops.PathOp.INTERSECTION)
            if not list(painted.verbs): return
            # 用实际绘制轮廓判定，保留一源像素间隙，避免相邻边缘的抗锯齿叠加。
            edge = pathops.Path(painted)
            edge.stroke(1, pathops.LineCap.ROUND_CAP, pathops.LineJoin.ROUND_JOIN, 4)
            edge.convertConicsToQuads(.01)
            guarded = pathops.op(painted, edge, pathops.PathOp.UNION)
            left, top, right, bottom = guarded.bounds
            for previous in regions:
                pl, pt, pr, pb = previous.bounds
                if right < pl or pr < left or bottom < pt or pb < top: continue
                if list(pathops.op(guarded, previous, pathops.PathOp.INTERSECTION).verbs):
                    raise UnsupportedGraphic('group opacity requires isolated compositing')
            regions.append(guarded)
            candidates.append((child, {**current, 'opacity':str(alpha)}, matrix, clip))

        for child in element:
            collect(child, style, matrix, clip, min(1, max(0, fraction(style['opacity']))))
        for child, current, matrix, clip in candidates:
            conversion = self.geometry(child, current, matrix, clip)
            self.parts.append({'id':child.get('id',local(child)), 'status':'native',
                               'groupOpacityBaked':True, **conversion})
        if candidates:
            self.slide.warn(self.layer, 'Group opacity applied to non-overlapping shapes; moving them to overlap may change transparency')

    def uniform_group(self, element, style, matrix, clip):
        """同色不透明轮廓先求并集，再统一合成，保留交叉区域的透明度和整体阴影。"""
        merged = pathops.Path()
        color = None
        sources = []

        def collect(el, inherited, current, area, first=False):
            nonlocal merged, color
            tag = local(el)
            if tag in ('defs', 'title', 'desc'): return
            attrs = style if first else style_for(el, inherited)
            if attrs.get('filter', 'none') != 'none' or any(attributes(el).get(key) == 'inherit' for key in ('opacity', 'clip-path')):
                raise UnsupportedGraphic('uniform union requires unfiltered opaque source paints')
            if not first:
                if fraction(attrs.get('opacity', 1)) != 1:
                    raise UnsupportedGraphic('uniform union cannot flatten child opacity')
                current = multiply(current, affine(el.get('transform')))
                if attrs.get('clip-path', 'none') != 'none':
                    area = pathops.op(area, self.clip_path(attrs['clip-path'], current), pathops.PathOp.INTERSECTION)
            if tag in ('svg', 'g'):
                for child in el: collect(child, attrs, current, area)
                return
            if tag not in DRAW: raise UnsupportedGraphic('unsupported uniform group element '+tag)
            path = path_for(el, attrs, self.viewport)
            for key in ('fill', 'stroke'):
                paint = attrs.get(key, 'black' if key == 'fill' else 'none')
                if paint == 'none': continue
                if key == 'stroke' and length(attrs.get('stroke-width', 1), math.hypot(*self.viewport)/math.sqrt(2)) <= 0: continue
                if paint.startswith('url('):
                    raise UnsupportedGraphic('uniform union requires solid paint')
                rgba = rgba_for(paint)
                if rgba[3] != 255 or fraction(attrs.get(key+'-opacity', 1)) != 1:
                    raise UnsupportedGraphic('uniform union cannot flatten translucent paint')
                painted = stroke_path(path, attrs, self.viewport, current) if key == 'stroke' else path.transform(*current)
                painted = pathops.op(painted, area, pathops.PathOp.INTERSECTION)
                if not list(painted.verbs): continue
                if color is not None and rgba != color:
                    raise UnsupportedGraphic('overlapping multicolor group requires isolated compositing')
                color = rgba
                merged = pathops.op(merged, painted, pathops.PathOp.UNION)
            sources.append(el.get('id', tag))

        collect(element, {}, matrix, clip, True)
        if not list(merged.verbs): return
        paint = '#%02x%02x%02x' % tuple(color[:3])
        self.emit(element, merged, self.paint(paint, fraction(style.get('opacity', 1)), merged.bounds, IDENTITY, merged.bounds))
        self.parts.append({'id':element.get('id', local(element)), 'status':'native',
                           'compositing':'uniform-union', 'sourceParts':sources, 'strokeOutlined':True})
        self.slide.warn(self.layer, 'Same-color opaque source shapes merged into one editable path before group effects; individual source shapes and stroke widths are not retained')

    def transparent_group(self, element, style, matrix, clip):
        start, parts, warnings = len(self.group), len(self.parts), len(self.slide.warnings)
        try:
            self.disjoint_group(element, style, matrix, clip)
        except UnsupportedGraphic:
            del self.group[start:]
            del self.parts[parts:]
            del self.slide.warnings[warnings:]
            self.uniform_group(element, style, matrix, clip)

    def filtered(self, element, inherited, matrix, clip, ancestors):
        style = style_for(element, inherited)
        try:
            effect = graphic_filter(self.resource(style['filter']))
        except ValueError as error:
            raise UnsupportedGraphic(str(error)) from error
        if effect['kind'] != 'shadow':
            return self.single_shape_effect(element, inherited, matrix, clip, ancestors, effect)
        base = multiply(matrix, affine(element.get('transform')))
        a, b, c, d, _, _ = base
        scale = math.hypot(a, b)
        if scale < 1e-8 or abs(scale-math.hypot(c, d)) > 1e-6 or abs(a*c+b*d) > 1e-6:
            raise UnsupportedGraphic('anisotropic or skewed shadow blur')
        size = self.layer.get('editor', self.layer['crop'])
        if abs(size['width']/self.viewport[0]-size['height']/self.viewport[1]) > 1e-6:
            raise UnsupportedGraphic('anisotropic layer scaling of shadow blur')
        if fraction(style.get('opacity', 1)) != 1:
            return self.hidden_shadow_regions(element, inherited, matrix, clip, ancestors, effect)
        bounds, source_alphas = [], []
        own_clip = style.get('clip-path', 'none') != 'none'

        def collect(el, parent, current, first=False):
            # 子部件的裁切与透明度由原生形状自身表示，阴影挂在形状或组合上（用户 2026-11-26 要求阴影不要是静态图片）。
            tag = local(el)
            if tag in ('defs', 'title', 'desc'): return
            attrs = style_for(el, parent)
            if not first and attrs.get('filter', 'none') != 'none':
                raise UnsupportedGraphic('nested shadow filters')
            current = multiply(current, affine(el.get('transform')))
            if tag in ('g', 'svg'):
                for child in el: collect(child, attrs, current)
                return
            if tag not in DRAW: raise UnsupportedGraphic('unsupported filtered graphic element '+tag)
            path = path_for(el, attrs, self.viewport)
            for key in ('fill', 'stroke'):
                paint = attrs.get(key, 'black' if key == 'fill' else 'none')
                if paint == 'none': continue
                opacity = fraction(attrs.get(key+'-opacity', 1))
                if paint.startswith('url(') and local(self.resource(paint)) == 'pattern':
                    # 材质铺满形状时，按形状轮廓投影与按图片 alpha 投影基本一致。
                    colors = [opacity]
                elif paint.startswith('url('):
                    colors = [color[3] for _, color in stops_for(self.resource(paint), opacity)]
                else:
                    colors = [rgba_for(paint)[3]/255*opacity]
                if not colors:
                    raise UnsupportedGraphic('empty shadow source paint')
                if key == 'stroke':
                    if length(attrs.get('stroke-width', 1), math.hypot(*self.viewport)/math.sqrt(2)) <= 0: continue
                    painted = stroke_path(path, attrs, self.viewport, current)
                else: painted = path.transform(*current)
                if list(painted.verbs):
                    bounds.append(painted.bounds)
                    source_alphas.append(colors)

        collect(element, inherited, matrix, True)
        if not bounds: return
        left, top = min(v[0] for v in bounds), min(v[1] for v in bounds)
        right, bottom = max(v[2] for v in bounds), max(v[3] for v in bounds)
        dx, dy = a*effect['dx']+c*effect['dy'], b*effect['dx']+d*effect['dy']
        padding = 4*effect['sigma']*scale
        x0, y0 = min(left, left+dx-padding), min(top, top+dy-padding)
        x1, y1 = max(right, right+dx+padding), max(bottom, bottom+dy+padding)
        footprint = rectangle(x0, y0, x1-x0, y1-y0)
        region = rectangle(*effect['frame']).transform(*base)
        if own_clip or any(list(pathops.op(footprint, area, pathops.PathOp.DIFFERENCE).verbs) for area in (clip, region)):
            # SVG 在图层边界、滤镜范围或裁切处截断阴影，多为拆层造成；原生阴影保持完整，更接近原图。
            self.slide.warn(self.layer, 'SVG shadow was cut by a clip or the layer bounds; the native PowerPoint shadow is drawn in full')

        start, part_start = len(self.group), len(self.parts)
        body = without_filter(element)
        # 滤镜输出范围同样截断主体，主体按滤镜范围裁切，阴影保持原生。
        self.walk(body, inherited, matrix, pathops.op(clip, region, pathops.PathOp.INTERSECTION), ancestors, strict=True)
        objects = list(self.group)[start:]
        if not objects: return
        # 多个对象共用阴影时挂在组合对象上，各形状保持原生；PowerPoint 按组合整体投影（LibreOffice 不显示组阴影）。
        prop = (objects[0].find('p:spPr', NS) if len(objects) == 1 and local(objects[0]) == 'sp'
                else self.effect_group(element, start).find('p:grpSpPr', NS))
        effects = node('a:effectLst', prop)
        shadow = node('a:outerShdw', effects, blurRad=emu(halo_blur(effect['sigma'], dx, dy)*scale*self.effect_scale),
                      dist=emu(math.hypot(dx, dy)*self.effect_scale), dir=round(math.degrees(math.atan2(dy, dx)) % 360*60000),
                      sx=100000, sy=100000, algn='ctr', rotWithShape=1)
        color = node('a:srgbClr', shadow, val=effect['color'][1:].upper())
        node('a:alpha', color, val=round(effect['opacity']*100000))
        for part in self.parts[part_start:]:
            part['effect'] = 'glow' if not effect['dx'] and not effect['dy'] else 'shadow'
            part['effectOwner'] = element.get('id', local(element))
        self.slide.warn(self.layer, 'SVG shadow/glow exported as an editable native shadow; blur appearance can vary between clients')

    def effect_group(self, element, start):
        # 把 start 之后新增的对象包成一个组合；子坐标与父坐标相同，外框取各对象外框的并集。
        objects = list(self.group)[start:]
        del self.group[start:]
        boxes = []
        for item in objects:
            frame = item.find('p:grpSpPr/a:xfrm' if local(item) == 'grpSp' else 'p:spPr/a:xfrm', NS)
            off, ext = frame.find('a:off', NS), frame.find('a:ext', NS)
            x, y = int(off.get('x')), int(off.get('y'))
            boxes.append((x, y, x+int(ext.get('cx')), y+int(ext.get('cy'))))
        left, top = min(b[0] for b in boxes), min(b[1] for b in boxes)
        right, bottom = max(b[2] for b in boxes), max(b[3] for b in boxes)
        group = node('p:grpSp', self.group)
        self.slide.identity(group, self.layer['boxId']+' / '+element.get('id', local(element))+' [effect group]', 'grpSp')
        frame = node('a:xfrm', node('p:grpSpPr', group))
        for tag, x, y in (('off', left, top), ('ext', right-left, bottom-top), ('chOff', left, top), ('chExt', right-left, bottom-top)):
            node('a:'+tag, frame, **({'x': x, 'y': y} if tag.endswith('ff') else {'cx': x, 'cy': y}))
        group.extend(objects)
        return group

    def isolated_effect_source(self, element, ancestors):
        if element is self.root:
            raise UnsupportedGraphic('root effects require isolated compositing')
        for ancestor in ancestors:
            attrs = attributes(ancestor)
            if (fraction(attrs.get('opacity', 1)) != 1 or attrs.get('filter', 'none') != 'none' or
                    attrs.get('clip-path', 'none') != 'none' or attrs.get('mask', 'none') != 'none'):
                raise UnsupportedGraphic('ancestor effects or clips require isolated compositing')

    def hidden_shadow_regions(self, element, inherited, matrix, clip, ancestors, effect):
        self.isolated_effect_source(element, ancestors)
        alpha = fraction(style_for(element, inherited).get('opacity', 1))
        if not 0 < alpha < 1:
            raise UnsupportedGraphic('unsupported filtered object opacity')
        if any(attributes(el).get('color-interpolation', 'sRGB') != 'sRGB' for el in ancestors):
            raise UnsupportedGraphic('solid regions require sRGB source paints')
        area = pathops.op(clip, rectangle(*effect['frame']).transform(*multiply(matrix, affine(element.get('transform')))),
                          pathops.PathOp.INTERSECTION)
        paints, sources = [], []

        def collect(el, parent, current, first=False):
            tag = local(el)
            if tag in ('defs', 'title', 'desc'): return
            attrs = style_for(el, parent)
            if ((not first and attrs.get('filter', 'none') != 'none') or
                    (not first and fraction(attrs.get('opacity', 1)) != 1) or
                    attrs.get('clip-path', 'none') != 'none' or attrs.get('mask', 'none') != 'none' or
                    attrs.get('color-interpolation', 'sRGB') != 'sRGB'):
                raise UnsupportedGraphic('nested compositing cannot flatten solid regions')
            current = multiply(current, affine(el.get('transform')))
            if tag in ('svg', 'g'):
                for child in el: collect(child, attrs, current)
                return
            if tag not in DRAW or attrs.get('stroke', 'none') != 'none':
                raise UnsupportedGraphic('solid regions require fill-only shapes')
            fill = attrs.get('fill', 'black')
            if fill == 'none': return
            if fill.startswith('url('):
                raise UnsupportedGraphic('solid regions cannot flatten gradients or patterns')
            rgba = rgba_for(fill)
            color = tuple(c/255 for c in rgba[:3])+(rgba[3]/255*fraction(attrs.get('fill-opacity', 1)),)
            path = path_for(el, attrs, self.viewport).transform(*current)
            if attrs.get('fill-rule') == 'evenodd': path = pathops.simplify(path)
            paints.append((path, color)); sources.append(el.get('id', tag))
            if len(paints) > 12:
                raise UnsupportedGraphic('solid compositing exceeds the source paint budget')

        collect(element, inherited, matrix, True)
        opaque = pathops.Path()
        for path, color in paints:
            if color[3] == 1: opaque = pathops.op(opaque, path, pathops.PathOp.UNION)
        # 用裁切前的源轮廓证明覆盖，并留一源像素内边距，避免抗锯齿边缘仍透出阴影。
        edge = pathops.Path(opaque)
        edge.stroke(2, pathops.LineCap.ROUND_CAP, pathops.LineJoin.ROUND_JOIN, 4)
        edge.convertConicsToQuads(.01)
        covered = pathops.op(opaque, edge, pathops.PathOp.DIFFERENCE)
        if list(pathops.op(area, covered, pathops.PathOp.DIFFERENCE).verbs):
            raise UnsupportedGraphic('shadow is not fully hidden by opaque source; group opacity requires isolated compositing')
        regions = solid_regions(paints, area)
        identifier = element.get('id', local(element))
        for index, (path, color) in enumerate(regions):
            fill = node('a:solidFill')
            clr = node('a:srgbClr', fill, val=''.join(f'{round(c*255):02X}' for c in color[:3]))
            node('a:alpha', clr, val=round(color[3]*alpha*100000))
            part = ET.Element('path', {'id': identifier+'-region-'+str(index+1)})
            self.emit(part, path, fill)
            self.parts.append({'id': part.get('id'), 'status': 'native', 'compositing': 'solid-regions',
                               'effectOwner': identifier, 'hiddenShadowRemoved': True, 'sourceParts': sources})
        self.slide.warn(self.layer, 'Hidden SVG shadow removed; group opacity applied to editable composited color regions. '
                        'Original object overlap and mixed colors do not recompute after independent edits')

    def bake_fill(self, el, attrs, branches):
        # 只改半透明填充；不透明填充会盖住内部光晕。渐变按色标逐个合成为新的渐变资源。
        value, opacity = attrs.get('fill', 'black'), fraction(attrs.get('fill-opacity', 1))
        if value == 'none': return
        if not value.startswith('url('):
            color = rgba_for(value)
            color = color[:3]+(color[3]/255*opacity,)
            if color[3] >= 1: return
            result = baked(color, branches)
            el.set('fill', '#%02x%02x%02x' % tuple(round(c) for c in result[:3])); el.set('fill-opacity', '%.4f' % result[3])
            return
        resource = self.resource(value)
        stops = stops_for(resource, opacity)
        children = [child for child in resource if local(child) == 'stop']
        if not children or all(color[3] >= 1 for _, color in stops): return
        clone = copy.deepcopy(resource)
        for child in [child for child in clone if local(child) == 'stop']: clone.remove(child)
        for offset, color in stops:
            result = baked(color, branches)
            ET.SubElement(clone, children[0].tag, {'offset': str(offset), 'stop-color': '#%02x%02x%02x' % tuple(round(c) for c in result[:3]),
                                                   'stop-opacity': '%.4f' % result[3]})
        name = (resource.get('id') or 'gradient')+'-lights-baked-'+str(len(self.resources))
        clone.set('id', name); self.resources[name] = clone
        el.set('fill', f'url(#{name})'); el.set('fill-opacity', '1')

    def single_shape_effect(self, element, inherited, matrix, clip, ancestors, effect):
        base = multiply(matrix, affine(element.get('transform')))
        a, b, c, d, _, _ = base
        scale = math.hypot(a, b)
        size = self.layer.get('editor', self.layer['crop'])
        if (scale < 1e-8 or abs(scale-math.hypot(c, d)) > 1e-6 or abs(a*c+b*d) > 1e-6 or
                abs(size['width']/self.viewport[0]-size['height']/self.viewport[1]) > 1e-6):
            raise UnsupportedGraphic('single-shape effects require isotropic filter coordinates and layer scaling')
        body = copy.deepcopy(element)
        sources, inks = [], []

        def collect(el, parent, current, first=False):
            tag = local(el)
            if tag in ('defs', 'title', 'desc'): return
            attrs = style_for(el, parent)
            if (not first and attrs.get('filter', 'none') != 'none') or attrs.get('clip-path', 'none') != 'none' or fraction(attrs.get('opacity', 1)) != 1:
                raise UnsupportedGraphic('single-shape effects exclude nested filters, source clips and object opacity')
            current = multiply(current, affine(el.get('transform')))
            if tag in ('g', 'svg'):
                for child in el: collect(child, attrs, current)
                return
            paint = attrs.get('fill', 'black')
            if tag not in DRAW:
                raise UnsupportedGraphic('unsupported filtered graphic element '+tag)
            path = path_for(el, attrs, self.viewport)
            if not list(path.verbs):
                raise UnsupportedGraphic('empty filtered geometry')
            if effect['kind']=='soft-edge':
                if paint=='none' or paint.startswith('url(') or attrs.get('stroke','none')!='none':
                    raise UnsupportedGraphic('soft edge requires one solid fill without a stroke')
                color = rgba_for(paint)
                sources.append((el,path.transform(*current).bounds,color,color[3]/255*fraction(attrs.get('fill-opacity',1))))
                return
            # 外光取完整图形的 alpha；渐变字面与线条可共用同一个原生外光。阴影强度由 PowerPoint 按形状 alpha 减弱；
            # 外发光不减弱，按源的平均 alpha 换算强度，并按源线宽拟合半径（见 powerpoint_glow_fit）。
            if LIGHTS_BAKE and effect['kind'] == 'lights':
                self.bake_fill(el, attrs, effect['branches'])
            boxes = []
            for key in ('fill','stroke'):
                value = attrs.get(key,'black' if key=='fill' else 'none')
                if value=='none': continue
                if value.startswith('url('):
                    resource = self.resource(value)
                    if local(resource) not in ('linearGradient','radialGradient'):
                        raise UnsupportedGraphic('lights require gradient or solid paint')
                ink = stroke_path(path,attrs,self.viewport,current) if key=='stroke' else path.transform(*current)
                if list(ink.verbs):
                    boxes.append(ink.bounds)
                    # 记录线宽（填充视为大面积）、平均 alpha 与外框半周长，外发光按主要光源拟合。
                    alphas = ([rgba[3] for _, rgba in stops_for(self.resource(value), 1)] if value.startswith('url(')
                              else [rgba_for(value)[3]/255])
                    width = (length(attrs.get('stroke-width', 1), math.hypot(*self.viewport)/math.sqrt(2))*math.hypot(current[0], current[1])
                             if key == 'stroke' else math.inf)
                    inks.append((ink.bounds[2]-ink.bounds[0]+ink.bounds[3]-ink.bounds[1], width,
                                 sum(alphas)/len(alphas)*fraction(attrs.get(key+'-opacity', 1)), el))
            if boxes:
                bounds = (min(v[0] for v in boxes),min(v[1] for v in boxes),max(v[2] for v in boxes),max(v[3] for v in boxes))
                sources.append((el,bounds,None,1))

        collect(body, inherited, matrix, True)
        if len(sources) > 1 and effect['kind'] == 'lights':
            # 多个形状共用的光效挂到组合对象上，按外框并集检查是否被裁切。
            boxes = [box for _, box, _, _ in sources]
            sources = [(None, (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)), None, 1)]
        if len(sources) != 1:
            raise UnsupportedGraphic('single-shape effects cannot flatten multiple source shapes')
        leaf, (left, top, right, bottom), color, alpha = sources[0]
        footprints = [rectangle(left, top, right-left, bottom-top)]
        if effect['kind'] == 'soft-edge':
            if effect['radius'] <= 0 or not math.isclose(effect['radius'], 2*effect['sigma'], rel_tol=1e-6):
                raise UnsupportedGraphic('soft-edge requires positive erosion radius equal to twice Gaussian sigma')
            if min(right-left, bottom-top) <= 2*effect['radius']*scale:
                raise UnsupportedGraphic('soft-edge erosion may eliminate narrow source geometry')
        else:
            branches = effect['branches']
            if alpha != 1 or any(v['sigma'] <= 0 for v in branches):
                raise UnsupportedGraphic('combined lights require opaque fill and positive Gaussian sigmas')
            halos = [v for v in branches if v['dx'] == v['dy'] == 0]
            if not halos:
                raise UnsupportedGraphic('combined lights require at least one zero-offset halo')
            halo = max(halos, key=lambda v: v['sigma'])
            shadow = next(v for v in branches if v is not halo)
            if len(halos) == 1 and halo is not branches[1]:
                raise UnsupportedGraphic('offset shadow must be merged behind the zero-offset halo')
            if len(halos) == 2 and (halo is not branches[0] or halo['sigma'] == shadow['sigma']):
                raise UnsupportedGraphic('dual halos require the broader halo behind the narrower one')
            for v in branches:
                dx, dy = a*v['dx']+c*v['dy'], b*v['dx']+d*v['dy']
                padding = 4*v['sigma']*scale
                footprints.append(rectangle(left+dx-padding, top+dy-padding, right-left+2*padding, bottom-top+2*padding))
        region = rectangle(*effect['frame']).transform(*base)
        if any(list(pathops.op(fp, area, pathops.PathOp.DIFFERENCE).verbs) for fp in footprints for area in (clip, region)):
            if effect['kind'] != 'lights':
                raise UnsupportedGraphic('single-shape effect footprint is clipped by filter, ancestor or layer bounds')
            self.slide.warn(self.layer, 'SVG shadow was cut by a clip or the layer bounds; the native PowerPoint shadow is drawn in full')
        body.attrib.pop('filter', None)
        if effect['kind'] == 'soft-edge':
            leaf.set('fill', '#%02x%02x%02x' % tuple(color[:3]))
            leaf.set('fill-opacity', str(alpha*alpha))
        # 光源透明度差别明显时，外发光挂到每个形状上：PowerPoint 外发光不随形状 alpha 减弱（标定），挂在组合上会让
        # 暗淡的半透明线条与亮线条发同样强的光（第十四轮 C08 左侧暗边变成亮双线）。阴影随形状 alpha 减弱，分挂与组合等效。
        # 只把暗淡的纯描边线条（无填充）分出去；半透明面维持在组合里（第十四轮 C16、M07 用组合效果已很接近）。
        alphas = [item[2] for item in inks]
        dim = lambda entries: bool(entries) and all(math.isfinite(entry[1]) for entry in entries) and max(entry[2] for entry in entries) < max(alphas)-.2
        per_shape = (effect['kind'] == 'lights' and len({id(item[3]) for item in inks}) > 1 and
                     any(dim([entry for entry in inks if entry[3] is item[3]]) for item in inks))
        if per_shape:
            for index, leaf in enumerate(el for el in body.iter() if any(item[3] is el for item in inks)):
                leaf.set('id', leaf.get('id') or f'{element.get("id", "lights")}-source-{index}')
        start, part_start = len(self.group), len(self.parts)
        self.walk(body, inherited, matrix, clip, ancestors, strict=True)
        objects = list(self.group)[start:]
        if per_shape and objects:
            # 按形状名找回光源元素，相邻且明暗同类的形状合成一个效果组合（保持原叠放顺序，组合内光晕仍压在形状下方）。
            prefix = self.layer['boxId']+' / '
            classified = []
            for item in objects:
                name = item.find('p:nvGrpSpPr/p:cNvPr' if local(item) == 'grpSp' else 'p:nvSpPr/p:cNvPr', NS).get('name', '')
                leaf_id = name[len(prefix):].split(' [')[0] if name.startswith(prefix) else None
                own = [entry for entry in inks if entry[3].get('id') == leaf_id]
                classified.append((item, own, not dim(own)))
            del self.group[start:]
            targets = []
            for _, run in itertools.groupby(classified, key=lambda entry: entry[2]):
                run = list(run)
                first = len(self.group)
                self.group.extend(item for item, _, _ in run)
                own = [entry for _, entries, _ in run for entry in entries]
                if len(run) == 1 and local(run[0][0]) == 'sp':
                    targets.append((node('a:effectLst', run[0][0].find('p:spPr', NS)), own))
                else:
                    targets.append((node('a:effectLst', self.effect_group(element, first).find('p:grpSpPr', NS)), own))
        elif len(objects) == 1 and local(objects[0]) == 'sp':
            targets = [(node('a:effectLst', objects[0].find('p:spPr', NS)), inks)]
        elif objects and effect['kind'] == 'lights':
            targets = [(node('a:effectLst', self.effect_group(element, start).find('p:grpSpPr', NS)), inks)]
        else:
            raise UnsupportedGraphic('effect body did not produce a single editable shape')
        if effect['kind'] == 'soft-edge':
            node('a:softEdge', targets[0][0], rad=emu(effect['radius']*scale*self.effect_scale))
        else:
            if LIGHTS_HALO == 'shadow' and len(halos) == 2:
                # 较宽光晕改用零距离阴影（轮廓直接模糊，细线自然变淡），较窄者用外发光。
                halo, shadow = shadow, halo
            for effects, own in targets:
                # 外发光不随线宽、源 alpha 减弱：按主要光源（外框半周长最大者）的线宽拟合半径与强度，再乘源的平均 alpha。
                own = own or inks
                weight = sum(item[0] for item in own) or 1
                thickness = max(own, key=lambda item: item[0])[1] if own else math.inf
                source_alpha = sum(item[0]*item[2] for item in own)/weight if own else 1
                radius_factor, alpha_factor = powerpoint_glow_fit(thickness/(halo['sigma']*scale))
                glow = node('a:glow', effects, rad=emu(halo['sigma']*radius_factor*scale*self.effect_scale))
                paint = node('a:srgbClr', glow, val=halo['color'][1:].upper())
                node('a:alpha', paint, val=round(halo['opacity']*alpha_factor*source_alpha*100000))
                dx, dy = a*shadow['dx']+c*shadow['dy'], b*shadow['dx']+d*shadow['dy']
                outer = node('a:outerShdw', effects, blurRad=emu(halo_blur(shadow['sigma'], dx, dy)*scale*self.effect_scale),
                             dist=emu(math.hypot(dx, dy)*self.effect_scale), dir=round(math.degrees(math.atan2(dy, dx)) % 360*60000),
                             sx=100000, sy=100000, algn='ctr', rotWithShape=1)
                paint = node('a:srgbClr', outer, val=shadow['color'][1:].upper())
                node('a:alpha', paint, val=round(shadow['opacity']*100000))
        for part in self.parts[part_start:]:
            part.update(effect=effect['kind'], effectOwner=element.get('id', local(element)), effectApproximation=True)
        self.slide.warn(self.layer, 'Restricted SVG '+effect['kind']+' approximated on one editable shape; native edge profiles can vary between clients')

    def isolated_svg(self, element, ancestors):
        root = ET.Element(self.root.tag, self.root.attrib)
        for defs in self.root.iter():
            if local(defs) == 'defs': root.append(copy.deepcopy(defs))
        parent = root
        for ancestor in ancestors[1:]:
            parent = ET.SubElement(parent, ancestor.tag, ancestor.attrib)
        if element is self.root:
            for child in self.root:
                if local(child) != 'defs': root.append(copy.deepcopy(child))
        else: parent.append(copy.deepcopy(element))
        return root

    def raster(self, element, ancestors, reason):
        self.slide.image(self.group, self.layer, render_svg(self.isolated_svg(element, ancestors),(self.slide.run/self.layer['svg']).parent))
        identifier = element.get('id', local(element))
        self.group[-1].find('p:nvPicPr/p:cNvPr', NS).set('name', self.layer['boxId']+' / '+identifier+' [image]')
        self.parts.append({'id': identifier, 'status': 'raster', 'reason': reason})
        self.slide.warn(self.layer, f'SVG part {identifier} exported as an image: {reason}; other supported parts remain editable')

    def has_appearance_effect(self, element, style):
        if style.get('filter','none')!='none': return True
        if local(element) in DRAW:
            return any(value.startswith('url(') and local(self.resource(value)) in ('linearGradient','radialGradient')
                       for value in (style.get('fill','none'), style.get('stroke','none')))
        return any(self.has_appearance_effect(child,style_for(child,style)) for child in element
                   if local(child) in DRAW | {'g','svg'})

    def walk(self, element, inherited, matrix, clip, ancestors, strict=False):
        tag = local(element)
        if tag in ('defs','title','desc'): return
        style = style_for(element, inherited)
        if fraction(style.get('opacity', 1)) <= 0: return
        object_start, part_start = len(self.group), len(self.parts)
        warning_start = len(self.slide.warnings)
        try:
            if self.slide.texture_text=='effects-appearance':
                composite = style.get('filter','none')!='none' or fraction(style.get('opacity',1))!=1
                if (tag in DRAW or composite) and self.has_appearance_effect(element,style):
                    self.raster(element,ancestors,'选择了渐变和光影外观保真导出')
                    return
            if style.get('filter', 'none') != 'none':
                self.filtered(element, inherited, matrix, clip, ancestors)
                return
            matrix = multiply(matrix, affine(element.get('transform')))
            if style.get('clip-path','none') != 'none':
                clip = pathops.op(clip, self.clip_path(style['clip-path'], matrix), pathops.PathOp.INTERSECTION)
            if tag in ('svg','g') and fraction(style.get('opacity',1)) != 1:
                self.transparent_group(element, style, matrix, clip)
                return
            if tag in DRAW:
                conversion = self.geometry(element, style, matrix, clip)
                self.parts.append({'id':element.get('id', tag), 'status':'native', **conversion})
            elif tag in ('svg','g'):
                for child in element: self.walk(child, style, matrix, clip, [*ancestors, element], strict=strict)
            else: raise UnsupportedGraphic('unsupported graphic element '+tag)
        except (UnsupportedGraphic, pathops.PathOpsError) as error:
            del self.group[object_start:]
            del self.parts[part_start:]
            del self.slide.warnings[warning_start:]
            if strict: raise
            self.raster(element, ancestors, str(error))

    def build(self):
        if self.layer.get('editor',{}).get('opacity',1) != 1:
            self.raster(self.root, [], 'layer opacity requires isolated compositing')
        else:
            self.walk(self.root, {}, IDENTITY, rectangle(0,0,*self.viewport), [])
        return self.parts
