"""文字效果栅格绘制：本体字形只负责定位和测量，效果在同一次排版上另行绘制，只扩大输出范围。"""
import math
import re
from functools import lru_cache

import numpy as np
from fontTools.ttLib import TTFont
from PIL import Image, ImageColor, ImageDraw, ImageFilter

if __package__:
    from .font_coverage import TEXT_UNITS
else:
    from font_coverage import TEXT_UNITS

# 每个片段内部由下到上合成，片段按文字顺序叠放；阴影位于整行之下。
LAYERS = ('stroke_below', 'decoration_under', 'fill', 'emoji', 'decoration_over', 'stroke_above')


# 单次 worker 只渲染一个候选；各片段共享已校验和解码的单元。
_pattern_tiles = {}


def load_pattern_tiles(text, folder):
    from texture_asset import read_tile
    import io
    _pattern_tiles.clear()
    for line in text['lines']:
        for span in line.get('style_runs', []):
            asset = span.get('pattern_asset')
            if asset and asset['sha256'] not in _pattern_tiles:
                data = read_tile(folder, 'textures/'+asset['sha256']+'.png')
                _pattern_tiles[asset['sha256']] = np.array(Image.open(io.BytesIO(data)).convert('RGBA'))


def paint_pattern(layer, asset, ink):
    # 公共材质的中间图只用于字形定位；最终 PNG 由页面坐标下的 SVG 统一绘制。
    if asset.get('texture'):
        return
    box = layer.getbbox()
    if not box:
        return
    tile = _pattern_tiles[asset['sha256']]
    left, top, right, bottom = box
    y, x = np.ogrid[top:bottom, left:right]
    pixels = tile[(y-ink[1]) % tile.shape[0], (x-ink[0]) % tile.shape[1]].copy()
    mask = np.array(layer.getchannel('A').crop(box), dtype=np.uint16)
    pixels[..., 3] = (pixels[..., 3] * mask + 127) // 255
    layer.paste(Image.fromarray(pixels), box)


def has_paint(line, spans=None):
    spans = spans or line.get('style_runs') or [line]
    return bool(line.get('fill_gradient')) or any(
        s.get('span_gradient') or s.get('pattern_asset') or s.get('stroke') or s.get('text_decoration') or s.get('fill_opacity', 1) != 1 for s in spans)


def padding(line):
    """本地栅格留白：描边外扩半宽，装饰线可越出字形墨迹。"""
    spans = line.get('style_runs') or [line]
    if not has_paint(line, spans):
        return 0
    extent = max([s['stroke']['width_px']/2 for s in spans if s.get('stroke')] +
                 [s['font_size_px']*.5+abs(s.get('text_decoration_offset_px',0))+s.get('text_decoration_thickness_px',0)/2
                  for s in spans if s.get('text_decoration')] + [0])
    return math.ceil(extent)+2


def rgba(color, opacity=1):
    return (*ImageColor.getrgb(color)[:3], round(255*opacity))


def with_opacity(image, opacity):
    if opacity >= 1:
        return image
    image = image.copy()
    image.putalpha(image.getchannel('A').point(lambda a: round(a*opacity)))
    return image


def paste(layer, image, position):
    """按整数位置叠加，裁掉画布外部分。"""
    x, y = position
    left, top = max(0, -x), max(0, -y)
    right, bottom = min(image.width, layer.width-x), min(image.height, layer.height-y)
    if right > left and bottom > top:
        layer.alpha_composite(image.crop((left, top, right, bottom)), (x+left, y+top))


def spaced_pieces(span, face, features=None):
    """保留单词内部的连字和字偶距，词距只加在普通空格和不换行空格之后。"""
    tracking = span.get('letter_spacing_px', 0)
    word = span.get('word_spacing_px', 0)
    pieces = TEXT_UNITS.findall(span['text']) if tracking else re.findall(r'[ \u00a0]+|[^ \u00a0]+',span['text'])
    pen = 0
    for piece in pieces:
        width = face.getlength(piece,features=None if tracking else features)
        if piece[0] in ' \u00a0': width += len(piece)*word
        yield piece, pen, width
        pen += width + tracking


def stroke_ring(layer, face, xy, text, width, color, features=None):
    """以轮廓为中线的环形描边，定位规则与 ImageDraw.text 相同，等价于 SVG stroke-width=width。"""
    x, y = xy
    start = (math.modf(x)[0], math.modf(y)[0])
    mask, offset = face.getmask2(text, mode='L', features=features, stroke_width=width/2,
                                 anchor='ls', start=start, stroke_filled=False)
    if not mask.size[0] or not mask.size[1]:
        return
    alpha = Image.frombytes('L', mask.size, bytes(mask))
    solid = Image.new('RGBA', alpha.size, color[:3]+(0,))
    solid.putalpha(alpha.point(lambda a: a*color[3]//255))
    paste(layer, solid, (int(x)+offset[0], int(y)+offset[1]))


@lru_cache(maxsize=64)
def decoration_metrics(file):
    """装饰线以 em 为单位、基线向上为正的中心位置与粗细，取字体自身度量。"""
    with TTFont(file, lazy=True) as font:
        return font_decoration_metrics(font)


def font_decoration_metrics(font):
    """源图与 PPTX 共用同一套字体装饰线度量。"""
    upem = font['head'].unitsPerEm
    post = font['post'] if 'post' in font else None
    os2 = font['OS/2'] if 'OS/2' in font else None
    thickness = post.underlineThickness if post and post.underlineThickness > 0 else upem*.05
    underline = post.underlinePosition if post and post.underlineThickness > 0 else -upem*.1
    strike_size = os2.yStrikeoutSize if os2 and os2.yStrikeoutSize > 0 else thickness
    strike = os2.yStrikeoutPosition-strike_size/2 if os2 and os2.yStrikeoutSize > 0 else upem*.3
    ascent = font['hhea'].ascent
    return {'underline': (underline/upem, thickness/upem), 'line-through': (strike/upem, strike_size/upem),
            'overline': ((ascent-thickness/2)/upem, thickness/upem)}


def draw_band(layer, x0, x1, center, thickness, color):
    """抗锯齿水平线段：按像素覆盖率计算，不吸附整数坐标。"""
    y0, y1 = center-thickness/2, center+thickness/2
    left, top = max(0, math.floor(x0)), max(0, math.floor(y0))
    right, bottom = min(layer.width, math.ceil(x1)), min(layer.height, math.ceil(y1))
    if right <= left or bottom <= top:
        return
    cols = np.arange(left, right)
    rows = np.arange(top, bottom)
    cover_x = np.clip(np.minimum(cols+1, x1)-np.maximum(cols, x0), 0, 1)
    cover_y = np.clip(np.minimum(rows+1, y1)-np.maximum(rows, y0), 0, 1)
    alpha = np.outer(cover_y, cover_x)*color[3]
    band = np.zeros((bottom-top, right-left, 4), np.uint8)
    band[..., :3] = color[:3]
    band[..., 3] = np.round(alpha).astype(np.uint8)
    layer.alpha_composite(Image.fromarray(band, 'RGBA'), (left, top))


def paint_line(size, items, x, baseline, draw_fill, ink, gradient=None):
    """按片段顺序合成，每段渐变共用整行本体框；及时释放片段图，避免按片段数保留整行画布。"""
    image = Image.new('RGBA', size)
    for span, face, offset, advance, resource, features in items:
        layers = {}
        def layer(name):
            if name not in layers:
                layers[name] = Image.new('RGBA', size)
            return layers[name]
        y = baseline+span['baseline_offset_px']
        if span.get('emoji'):
            box = span['glyph_ink_bbox']
            paste(layer('emoji'), face, (round(x+offset+box[0]), round(y+box[1])))
        else:
            single = Image.new('RGBA', size)
            draw_fill(ImageDraw.Draw(single), span, face, offset, span['color'])
            layer('fill').alpha_composite(with_opacity(single, span.get('fill_opacity', 1)))
            stroke = span.get('stroke')
            if stroke:
                target = layer('stroke_below' if stroke['paint_order'] == 'stroke_below' else 'stroke_above')
                color = rgba(stroke['color'], stroke['opacity'])
                spacing = span.get('letter_spacing_px', 0)
                if spacing or span.get('word_spacing_px'):
                    for part,pen,_ in spaced_pieces(span,face,features):
                        stroke_ring(target, face, (x+offset+pen,y), part, stroke['width_px'], color, None if spacing else features)
                else:
                    stroke_ring(target, face, (x+offset, y), span['text'], stroke['width_px'], color, features)
        for kind in span.get('text_decoration', []):
            position, thickness = decoration_metrics(resource['file'])[kind]
            size_px = span['font_size_px']
            color = rgba(span.get('text_decoration_color',span['color']), span.get('fill_opacity',1))
            offset_y = span.get('text_decoration_offset_px',-position*size_px)
            height = span.get('text_decoration_thickness_px',max(1,thickness*size_px))
            if any(k.startswith('text_decoration_') for k in span):
                span.setdefault('decoration_bands',[]).append(dict(kind=kind,dy=offset_y-height/2,width=advance,height=height))
            draw_band(layer('decoration_over' if kind == 'line-through' else 'decoration_under'),
                      x+offset, x+offset+advance, y+offset_y, height, color)
        if not span.get('emoji') and stroke and stroke.get('gradient') and single.getbbox():
            bounds = single.getbbox() if span.get('local_stroke_gradient') else ink
            span['stroke_gradient_offset'] = [bounds[0]-x, bounds[1]-baseline, bounds[2]-x, bounds[3]-baseline]
            apply_gradient(target, bounds, stroke['gradient'])
        if span.get('pattern_asset') and 'fill' in layers:
            paint_pattern(layers['fill'], span['pattern_asset'], ink)
        elif 'span_gradient' in span and 'fill' in layers:
            bounds = single.getbbox()
            if span['span_gradient'] and bounds:
                span['gradient_offset'] = [bounds[0]-x, bounds[1]-baseline, bounds[2]-x, bounds[3]-baseline]
                apply_gradient(layers['fill'], bounds, span['span_gradient'])
        elif gradient and 'fill' in layers:
            apply_gradient(layers['fill'], ink, gradient)
        for name in LAYERS:
            if name in layers:
                image.alpha_composite(layers[name])
    return image


def apply_gradient(layer, box, gradient):
    """按字形框计算色标位置，仅分配可见笔画像素范围内的数组。"""
    painted = layer.getbbox()
    if not painted:
        return
    x0, y0, x1, y1 = box
    w, h = x1-x0, y1-y0
    l,t,r,b = painted
    ys, xs = np.ogrid[t:b, l:r]
    if gradient.get('type') == 'radial':
        u,v = gradient['center']
        radius = gradient['radius']*min(w,h)
        t = np.hypot(xs+.5-x0-u*w, ys+.5-y0-v*h)/radius
    else:
        sx, sy = x0+gradient['start'][0]*w, y0+gradient['start'][1]*h
        dx, dy = x0+gradient['end'][0]*w-sx, y0+gradient['end'][1]*h-sy
        t = ((xs+.5-sx)*dx+(ys+.5-sy)*dy)/(dx*dx+dy*dy)
    offsets = [s['offset'] for s in gradient['stops']]
    colors = [rgba(s['color'], s['opacity']) for s in gradient['stops']]
    pixels = np.asarray(layer.crop(painted)).astype(np.float64)
    for channel in range(3):
        pixels[..., channel] = np.interp(t, offsets, [c[channel] for c in colors])
    pixels[..., 3] *= np.interp(t, offsets, [c[3] for c in colors])/255
    layer.paste(Image.fromarray(np.round(pixels).astype(np.uint8), 'RGBA'), painted)


def shadow_image(layer, shadow):
    """页面坐标阴影：偏移不随文字旋转；blur_px 为 CSS 模糊半径，高斯标准差为其一半。"""
    alpha = layer.getchannel('A')
    dx, dy = shadow['offset_x_px'], shadow['offset_y_px']
    if dx or dy:
        alpha = alpha.transform(alpha.size, Image.Transform.AFFINE, (1, 0, -dx, 0, 1, -dy), Image.Resampling.BICUBIC)
    if shadow['blur_px']:
        alpha = alpha.filter(ImageFilter.GaussianBlur(shadow['blur_px']/2))
    if shadow['opacity'] < 1:
        alpha = alpha.point(lambda a: round(a*shadow['opacity']))
    image = Image.new('RGBA', layer.size, rgba(shadow['color'])[:3]+(0,))
    image.putalpha(alpha)
    return image


def shadow_extent(box, shadow):
    reach = math.ceil(1.5*shadow['blur_px'])+1
    return (box[0]+shadow['offset_x_px']-reach, box[1]+shadow['offset_y_px']-reach,
            box[2]+shadow['offset_x_px']+reach, box[3]+shadow['offset_y_px']+reach)
