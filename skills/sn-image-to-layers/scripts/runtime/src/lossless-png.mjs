import sharp from 'sharp';

// sharp 的调色板选项会量化颜色；所有生成的 PNG 保留完整通道。
export const losslessPng=Object.freeze({compressionLevel:9,adaptiveFiltering:true,palette:false});

// 栅格化只执行一次；两个无损编码顺序执行，避免重复解析 SVG 和并发放大内存。
export async function encodeLosslessPNG(input,options={}) {
  const {data,info}=await sharp(input,{...options,limitInputPixels:32000000}).ensureAlpha().raw().toBuffer({resolveWithObject:true});
  if(info.width*info.height>32000000)throw Error('text_output_too_large');
  const current=await sharp(data,{raw:info}).png(losslessPng).toBuffer();
  const alternative=await sharp(data,{raw:info}).png({...losslessPng,adaptiveFiltering:false}).toBuffer();
  return alternative.length<current.length?alternative:current;
}
