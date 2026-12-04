"""用已有透明文字图层校准原生文字字距，不改变字号、基线或字形。"""
import io
import hashlib
import math
import unicodedata

from fontTools.pens.boundsPen import BoundsPen
from fontTools.ttLib import TTFont
from PIL import Image, ImageFont, ImageDraw, ImageChops


class TextWidthCalibration:
    def __init__(self):
        self.fonts = {}

    def metrics(self, run):
        data = run['font_data']
        if data is None or run.get('emoji'):
            return None
        key = hashlib.sha256(data).digest()
        if key not in self.fonts:
            font = TTFont(io.BytesIO(data))
            self.fonts[key] = (font, font.getGlyphSet(), font.getBestCmap(), {})
        font, glyphs, cmap, bounds = self.fonts[key]
        scale = run['size'] / font['head'].unitsPerEm
        pen, boxes, advances = 0, [], []
        for i, char in enumerate(run['text']):
            # 组合、双向和复杂脚本保留原 shaping，不以字符数分摊补偿。
            if (unicodedata.category(char).startswith(('M', 'C')) or
                    unicodedata.bidirectional(char) in ('R', 'AL', 'AN') or
                    0x900 <= ord(char) <= 0x1cff or 0x1100 <= ord(char) <= 0x11ff):
                return None
            name = cmap.get(ord(char))
            if name is None:
                return None
            if name not in bounds:
                p = BoundsPen(glyphs); glyphs[name].draw(p)
                bounds[name] = p.bounds
            box = bounds[name]
            if box:
                boxes.append((i, pen + box[0]*scale, pen + box[2]*scale))
            advance = font['hmtx'][name][0]*scale
            advances.append(advance)
            pen += advance
        if len(boxes) < 2:
            return None
        return boxes, advances, pen

    def verify_edge(self, run, mask, y0, y1, source_layout):
        # 优先使用原渲染记录；旧素材没有记录时，只有复画吻合才能判断是否裁切。
        for row in source_layout:
            if (row.get('text') != run['text'] or row.get('font_sha256') != run.get('font_face', {}).get('originalHash') or
                    any(row.get(key) is None or abs(row[key]-value) > .01 for key, value in (
                        ('x',run['x']),('baseline',run['baseline']),('font_size_px',run['size']),
                        ('letter_spacing_px',float(run['style'].get('letter-spacing',0)))))):
                continue
            bbox = row.get('rendered_ink_bbox')
            if not bbox or len(bbox) != 4:
                continue
            x,y,w,h = bbox
            bounds = [x,y,x+w,y+h]
            clipped = x < -.5 or y < -.5 or x+w > mask.width+.5 or y+h > mask.height+.5
            target = mask.crop((0,y0,mask.width,y1)).getbbox()
            visible = [max(0,x),max(y0,y),min(mask.width,x+w),min(y1,y+h)]
            if target and max(abs(a-b) for a,b in zip(visible,[target[0],target[1]+y0,target[2],target[3]+y0])) <= 1:
                return {'method':'source_layout','status':'clipped' if clipped else 'complete','bounds':bounds}
        face = ImageFont.truetype(io.BytesIO(run['font_data']), size=run['size'])
        tracking = float(run['style'].get('letter-spacing',0))
        pad = math.ceil(run['size']*2+4)
        width = max(mask.width,math.ceil(run['x']+sum(face.getlength(c)+tracking for c in run['text'])))
        replay = Image.new('L',(width+2*pad,mask.height+2*pad)); draw = ImageDraw.Draw(replay)
        pen = run['x']+pad
        if tracking:
            for char in run['text']:
                draw.text((pen,run['baseline']+pad),char,font=face,fill=255,anchor='ls')
                pen += face.getlength(char)+tracking
        else:
            draw.text((pen,run['baseline']+pad),run['text'],font=face,fill=255,anchor='ls')
        replay = replay.point(lambda a:255 if a >= 64 else 0)
        actual = mask.crop((0,y0,mask.width,y1))
        candidate = replay.crop((pad,pad+y0,pad+mask.width,pad+y1))
        overlap = sum(ImageChops.darker(actual,candidate).histogram()[1:])
        union = sum(ImageChops.lighter(actual,candidate).histogram()[1:])
        match = overlap/max(1,union)
        bbox = replay.getbbox()
        if not bbox or match < .99:
            return {'method':'raster_replay','status':'unverified','maskIoU':match}
        bounds = [bbox[0]-pad,bbox[1]-pad,bbox[2]-pad,bbox[3]-pad]
        clipped = bounds[0] < 0 or bounds[1] < 0 or bounds[2] > mask.width or bounds[3] > mask.height
        return {'method':'raster_replay','status':'clipped' if clipped else 'complete','bounds':bounds,'maskIoU':match}

    def apply(self, lines, image_path, expected_size, source_layout=()):
        if not lines or not image_path.is_file():
            return []
        with Image.open(image_path) as image:
            if image.mode != 'RGBA' or image.size != tuple(expected_size):
                return []
            alpha = image.getchannel('A')
        if alpha.getextrema()[0] != 0:
            return []
        mask = alpha.point(lambda a: 255 if a >= 64 else 0)
        records, intervals = [], []
        for line in lines:
            intervals.append((min(r['baseline']+r['ink'][1] for r in line['runs']),
                              max(r['baseline']+r['ink'][3] for r in line['runs'])))
        for index, line in enumerate(lines):
            record = {'line': index, 'status': 'skipped'}
            records.append(record)
            if len(line['runs']) != 1 or tuple(line['matrix']) != (1, 0, 0, 1, 0, 0):
                record['reason'] = 'positioned fragments or transformed text need source advance metrics'
                continue
            top, bottom = intervals[index]
            if any(j != index and min(bottom, b)-max(top, t) > 0 for j, (t, b) in enumerate(intervals)):
                record['reason'] = 'overlapping text rows cannot be separated in the source raster'
                continue
            run = line['runs'][0]
            if run['style'].get('font-feature-settings'):
                record['reason'] = 'explicit font features must retain their original shaping'
                continue
            metrics = self.metrics(run)
            if metrics is None:
                record['reason'] = 'font metrics unavailable or text requires complex shaping'
                continue
            boxes, advances, advance = metrics
            first, last = boxes[0][0], boxes[-1][0]
            if first != 0:
                record['reason'] = 'leading whitespace requires separate advance metrics'
                continue
            # 行间空白仅用于分隔图像；片段间的水平留白绝不计入字距。
            above = max((b for j, (_, b) in enumerate(intervals) if j != index and b <= top), default=0)
            below = min((t for j, (t, _) in enumerate(intervals) if j != index and t >= bottom), default=mask.height)
            y0, y1 = max(0, math.floor((above+top)/2)), min(mask.height, math.ceil((below+bottom)/2))
            target = mask.crop((0, y0, mask.width, y1)).getbbox() if y1 > y0 else None
            if not target:
                record['reason'] = 'no source ink in the expected text row'
                continue
            tracking = float(run['style'].get('letter-spacing', 0))
            left = min(x + i*tracking for i, x, _ in boxes)
            right = max(x + i*tracking for i, _, x in boxes)
            width = right-left
            target_width = target[2]-target[0]
            # 裁切、错误图层和不相符的字高不能作为可靠的排版目标。
            mismatches = {
                'left_clipped': target[0] == 0 and run['x']+left < -1,
                'touches_right_edge': target[2] == mask.width,
                'x_mismatch': abs(target[0] - (run['x']+left)) > max(2, run['size']*.15),
                'y_mismatch': abs((target[1]+target[3])/2+y0 - (top+bottom)/2) > max(2, run['size']*.2),
                'width_mismatch_over_25pct': abs(target_width-width) > width*.25,
            }
            if mismatches['touches_right_edge'] and not any(v for k,v in mismatches.items() if k != 'touches_right_edge'):
                record['edgeVerification'] = self.verify_edge(run, mask, y0, y1, source_layout)
                mismatches['touches_right_edge'] = record['edgeVerification']['status'] != 'complete'
            if any(mismatches.values()):
                record['reason'] = 'source raster bounds do not reliably match the text fragment'
                record.update(reasonDetails=[key for key, failed in mismatches.items() if failed],
                              sourceInkWidth=target_width, nativeInkWidth=width)
                continue
            correction = (target_width-width)/(last-first)
            if min(advances)+tracking+correction <= 0:
                record['reason'] = 'calibration would reverse character advances'
                continue
            if abs(target_width-width) <= 2:
                record.update(status='within_tolerance', sourceInkWidth=target_width, nativeInkWidth=width)
                continue
            calibrated = tracking+correction
            run['style'] = {**run['style'], 'letter-spacing':calibrated,
                            'font-kerning':'none', 'font-variant-ligatures':'none'}
            run['width'] = advance+calibrated*max(0, len(run['text'])-1)
            run['ink'] = (min(x+i*calibrated for i, x, _ in boxes), run['ink'][1],
                          max(x+i*calibrated for i, _, x in boxes), run['ink'][3])
            record.update(status='calibrated', source='layer_alpha', sourceInkWidth=target_width,
                          nativeInkWidth=width, originalTracking=tracking, tracking=calibrated)
        return records
