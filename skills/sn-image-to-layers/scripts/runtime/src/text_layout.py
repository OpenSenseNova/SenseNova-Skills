"""段落分组与原图位置校准，只使用已有字体和裁剪，不执行文字识别。"""
import math

from PIL import Image, ImageChops, ImageColor


def height_tolerance(height):
    return max(2, min(8, math.ceil(height * .10)))


def paragraph_groups(lines):
    groups = []
    for index, line in enumerate(lines):
        previous = lines[index - 1] if index else None
        if previous and (line.get('paragraph_id') is not None or previous.get('paragraph_id') is not None):
            same = line.get('paragraph_id') is not None and line.get('paragraph_id') == previous.get('paragraph_id')
        elif previous:
            signature = lambda value: [(s['font_key'], s['font_size_px']) for s in value.get('style_runs') or [value]]
            gap = line['bbox'][1] - previous['bbox'][1]
            same = (signature(line) == signature(previous) and line.get('align', 'left') == previous.get('align', 'left')
                    and 0 < gap <= 1.8 * max(line['bbox'][3], previous['bbox'][3])
                    and abs(line['bbox'][0] - previous['bbox'][0]) <= max(4, line['font_size_px'] * .5))
        else:
            same = False
        if same:
            groups[-1].append(index)
        else:
            groups.append([index])
    return groups


def foreground_mask(source, lines, region, tolerance=64):
    crop = source.crop(region).convert('RGBA')
    rgb = crop.convert('RGB')
    mask = Image.new('L', rgb.size)
    colors = {s['color'] for line in lines for s in line.get('style_runs') or [line]}
    for color in colors:
        difference = ImageChops.difference(rgb, Image.new('RGB', rgb.size, ImageColor.getrgb(color)))
        r, g, b = difference.split()
        distance = ImageChops.lighter(ImageChops.lighter(r, g), b)
        mask = ImageChops.lighter(mask, distance.point([255 if n < tolerance else 0 for n in range(256)]))
    return ImageChops.darker(mask, crop.getchannel('A').point([255 if n >= 128 else 0 for n in range(256)]))


def calibrate_positions(image, lines, groups, source):
    output = Image.new('RGBA', image.size)
    records = []
    for indices in groups:
        members = [lines[i] for i in indices]
        radius = min(12, max(4, round(max(l['font_size_px'] for l in members) * .2)))
        boxes = [l['rendered_ink_bbox'] for l in members]
        # 仅在该段落附近比较文字颜色，避免把整张背景当作匹配目标。
        region = (max(0, math.floor(min(b[0] for b in boxes) - radius)),
                  max(0, math.floor(min(b[1] for b in boxes) - radius)),
                  min(image.width, math.ceil(max(b[0] + b[2] for b in boxes) + radius)),
                  min(image.height, math.ceil(max(b[1] + b[3] for b in boxes) + radius)))
        group_image = Image.new('RGBA', image.size)
        # 图层来自每行实际渲染，不能按矩形从合成图抠取，否则相邻段落会被带入。
        for line in members:
            group_image.alpha_composite(line.pop('_image'))
        part = group_image.crop(region)
        alpha = part.getchannel('A').point([0 if n < 96 else 255 for n in range(256)])
        target = foreground_mask(source, members, region)
        area = lambda mask: mask.histogram()[255]
        count, expected = area(target), area(alpha)
        initial, best, dx, dy = 0., 0., 0, 0
        status = 'insufficient_evidence'
        if expected and .35 * expected <= count <= 2.5 * expected and count < target.width * target.height * .55:
            def score(x, y):
                shifted = Image.new('L', alpha.size)
                shifted.paste(alpha, (x, y))
                return 2 * area(ImageChops.darker(target, shifted)) / (count + expected)
            initial = best = score(0, 0)
            ink = group_image.getbbox()
            for y in range(max(-radius, -ink[1]), min(radius, image.height - ink[3]) + 1):
                for x in range(max(-radius, -ink[0]), min(radius, image.width - ink[2]) + 1):
                    candidate = score(x, y)
                    if candidate > best + 1e-6:
                        best, dx, dy = candidate, x, y
            if best >= .45 and best - initial >= .015:
                status = 'adjusted'
            else:
                dx = dy = 0
                status = 'kept' if initial >= .45 else 'insufficient_evidence'
        moved = Image.new('RGBA', image.size)
        moved.paste(group_image, (dx, dy))
        output.alpha_composite(moved)
        for line in members:
            line['x'] += dx
            line['baseline'] += dy
            line['rendered_ink_bbox'][0] += dx
            line['rendered_ink_bbox'][1] += dy
        records.append({'lines': indices, 'status': status, 'dx': dx, 'dy': dy,
                        'score_before': round(initial, 4), 'score_after': round(best if status == 'adjusted' else initial, 4)})
    return output, records


def measure_ink_boxes(lines, source):
    """用可靠原图前景补测或小幅纠正墨迹框，保留证据不足的模型几何。"""
    records = []
    for index, line in enumerate(lines):
        if line.get('content_status') == 'partial':
            records.append({'line': index, 'status': 'insufficient_evidence', 'reason': 'partial_content'})
            continue
        x, y, w, h = line['bbox']
        region = (math.floor(x), math.floor(y), min(source.width, math.ceil(x + w)), min(source.height, math.ceil(y + h)))
        mask = foreground_mask(source, [line], region)
        count = mask.histogram()[255]
        tight_count = foreground_mask(source, [line], region, tolerance=32).histogram()[255]
        occupied = count / max(1, mask.width * mask.height)
        bounds = mask.getbbox()
        if bounds and .025 <= occupied <= .55 and tight_count >= .6 * count:
            # 去掉只有极少像素的纹理噪点，保留有笔画支持的行列。
            columns = [mask.crop((i, 0, i + 1, mask.height)).histogram()[255] for i in range(mask.width)]
            rows = [mask.crop((0, i, mask.width, i + 1)).histogram()[255] for i in range(mask.height)]
            xs = [i for i, value in enumerate(columns) if value >= max(2, mask.height * .04)]
            ys = [i for i, value in enumerate(rows) if value >= max(2, mask.width * .006)]
            if xs and ys and xs[-1] > xs[0] and ys[-1] > ys[0]:
                measured = [region[0] + xs[0], region[1] + ys[0], xs[-1] - xs[0] + 1, ys[-1] - ys[0] + 1]
                previous = line.get('ink_bbox')
                limit = max(4, line['font_size_px'] * .2)
                edges = lambda b: (b[0], b[1], b[0]+b[2], b[1]+b[3])
                if previous is None or max(abs(a-b) for a,b in zip(edges(previous), edges(measured))) <= limit:
                    line['ink_bbox'] = measured
                    line['ink_bbox_source'] = 'source_pixels'
                    records.append({'line': index, 'status': 'measured' if previous is None else 'corrected' if previous != measured else 'verified',
                                    'ink_bbox': measured, **({'previous_ink_bbox': previous} if previous is not None else {})})
                    continue
                records.append({'line': index, 'status': 'model_geometry', 'reason': 'large_displacement',
                                'observed_ink_bbox': measured, 'previous_ink_bbox': previous,
                                'max_edge_delta': max(abs(a-b) for a,b in zip(edges(previous), edges(measured))),
                                'automatic_correction_limit': limit})
                continue
        records.append({'line': index, 'status': 'model_geometry' if 'ink_bbox' in line else 'insufficient_evidence'})
    return records
