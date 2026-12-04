import {losslessPng} from './lossless-png.mjs';
import sharp from 'sharp';

export const outputFrame = value => value.renderWindow ?? value.crop;

export function displayFrame(value) {
  const frame = outputFrame(value), placement = value.placement;
  return {x: placement?.x ?? value.crop.x, y: placement?.y ?? value.crop.y,
    width: placement?.width ?? frame.width, height: placement?.height ?? frame.height};
}

// 只为显式放置变换重采样；原始资产与校验尺寸不变。
export async function resizePlacedImage(input, assetFrame, frame) {
  const metadata = await sharp(input).metadata();
  if (metadata.width !== assetFrame.width || metadata.height !== assetFrame.height)
    throw Error('Placement source image dimensions differ from the asset frame');
  if (frame.width === assetFrame.width && frame.height === assetFrame.height) return input;
  return sharp(input).resize(frame.width, frame.height, {fit: 'fill'}).png(losslessPng).toBuffer();
}

export function shiftText(text, dx, dy) {
  const shifted = structuredClone(text);
  for (const line of shifted.lines) {
    for (const key of ['bbox', 'ink_bbox']) if (line[key]) {
      line[key][0] += dx; line[key][1] += dy;
    }
    for(const row of line.line_layouts??[]){row.x+=dx;row.baseline_y+=dy;}
    if (line.baseline_y != null) line.baseline_y += dy;
  }
  return shifted;
}

// 只裁切预览的可见交集；完整资产和页面坐标保持不变。
export async function imageWindow(input, frame) {
  const metadata = await sharp(input).metadata();
  const left = Math.max(0, frame.x), top = Math.max(0, frame.y);
  const right = Math.min(metadata.width, frame.x + frame.width), bottom = Math.min(metadata.height, frame.y + frame.height);
  const overlays = [];
  if (right > left && bottom > top) overlays.push({
    input: await sharp(input).extract({left, top, width: right-left, height: bottom-top}).png(losslessPng).toBuffer(),
    left: left-frame.x, top: top-frame.y,
  });
  return sharp({create: {width: frame.width, height: frame.height, channels: 4, background: '#00000000'}})
    .composite(overlays).png(losslessPng).toBuffer();
}
