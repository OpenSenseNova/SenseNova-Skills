import path from 'node:path';
import {mkdir,readFile,writeFile} from 'node:fs/promises';
import {createHash} from 'node:crypto';
import {execFile} from 'node:child_process';
import {promisify} from 'node:util';
import {fileURLToPath} from 'node:url';
import sharp from 'sharp';
import {losslessPng} from './lossless-png.mjs';
import {imageWindow} from './render-window.mjs';
import {normalizeBaselinePath} from './text-path-layout.mjs';
import {pathD} from './text-path-geometry.mjs';

const hash=bytes=>createHash('sha256').update(bytes).digest('hex');
const num=n=>Number.isFinite(n)&&Math.abs(n)<=100000;
const box=b=>Array.isArray(b)&&b.length===4&&b.every(num)&&b[2]>b[0]&&b[3]>b[1];
const fields=(v,allowed)=>v&&typeof v==='object'&&!Array.isArray(v)&&Object.keys(v).every(k=>allowed.includes(k));
export function validateExtractionSpec(spec,{trusted=false}={}){
  if(!fields(spec,['operation','contour','output_bbox',...(trusted?['alpha_mask']:[])]))throw Error('Invalid extraction fields');
  if(['rectangular_crop','simple_matting'].includes(spec.operation)){
    if(Object.keys(spec).length!==1)throw Error('Legacy extraction operation takes no contour parameters');
    return spec;
  }
  if(spec.operation!=='contour_clip'&&!(trusted&&spec.operation==='alpha_mask'))throw Error('Unknown extraction operation');
  if(spec.output_bbox!==undefined&&!box(spec.output_bbox))throw Error('Invalid extraction output_bbox');
  if(spec.operation==='alpha_mask'){
    if(spec.contour||!fields(spec.alpha_mask,['sha256','source_sha256'])||![spec.alpha_mask.sha256,spec.alpha_mask.source_sha256].every(v=>/^[0-9a-f]{64}$/.test(v)))throw Error('Invalid extraction alpha mask');
    return spec;
  }
  if(spec.alpha_mask)throw Error('Contour and alpha mask are distinct extraction inputs');
  const c=spec.contour;
  if(['rect','roundrect','ellipse'].includes(c?.type)){
    if(!fields(c,c.type==='roundrect'?['type','bbox','radius_px']:['type','bbox'])||!box(c.bbox)||c.type==='roundrect'&&(!num(c.radius_px)||c.radius_px<0))throw Error('Invalid extraction contour');
  }else if(c?.type==='polygon'){
    if(!fields(c,['type','points'])||!Array.isArray(c.points)||c.points.length<3||c.points.length>256||c.points.some(p=>!Array.isArray(p)||p.length!==2||!p.every(num)))throw Error('Invalid extraction polygon');
  }else if(c?.type==='path'){
    if(!fields(c,['type','commands'])||c.commands?.at(-1)?.[0]!=='Z')throw Error('Extraction path must be closed');
    normalizeBaselinePath({text:'mask',baseline_path:{geometry:c}});
  }else throw Error('Unsupported extraction contour');
  return spec;
}
function contourMarkup(c){
  if(c.type==='polygon')return '<polygon points="'+c.points.map(p=>p.join(',')).join(' ')+'"/>';
  if(c.type==='path')return '<path d="'+pathD(c)+'"/>';
  const [x,y,right,bottom]=c.bbox,w=right-x,h=bottom-y;
  if(c.type==='ellipse')return `<ellipse cx="${x+w/2}" cy="${y+h/2}" rx="${w/2}" ry="${h/2}"/>`;
  return `<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="${c.type==='roundrect'?Math.min(c.radius_px,w/2,h/2):0}"/>`;
}
const execute=promisify(execFile);
// 规划轮廓只是粗定位：读取原图外扩约 8% 的上下文，用 GrabCut 把轮廓吸附到实际边缘。
// 无法初始化或结果与规划轮廓重合度低于 0.8（多为颜色相近被挖空）时保留规划轮廓。
async function refineContour(job,spec,frame,source,sourceHash){
  const {width:W,height:H}=job.canvas??await sharp(source).metadata();
  const pad=Math.max(6,Math.floor(.08*Math.max(frame.width,frame.height)));
  const wx=Math.max(0,frame.x-pad),wy=Math.max(0,frame.y-pad),ww=Math.min(W,frame.x+frame.width+pad)-wx,wh=Math.min(H,frame.y+frame.height+pad)-wy;
  const dir=path.join(job.dir,'contour-refine');await mkdir(dir,{recursive:true});
  const svg=`<svg xmlns="http://www.w3.org/2000/svg" width="${ww}" height="${wh}" viewBox="${wx} ${wy} ${ww} ${wh}"><g fill="white">${contourMarkup(spec.contour)}</g></svg>`;
  const rough=path.join(dir,'rough.png'),output=path.join(dir,'alpha.png'),input=path.join(dir,'input.json');
  await sharp(await sharp(Buffer.from(svg)).ensureAlpha().extractChannel(3).raw().toBuffer(),{raw:{width:ww,height:wh,channels:1}}).toColourspace('b-w').png().toFile(rough);
  await writeFile(input,JSON.stringify({source:path.resolve(job.sourcePath),window:[wx,wy,ww,wh],rough,frame:[frame.x,frame.y,frame.width,frame.height],output,
    seed:parseInt(sourceHash.slice(0,8),16)^(frame.x*7919+frame.y)}));
  let result;
  try{
    const {stdout}=await execute(job.python??process.env.TEXT_PYTHON??'python3',[fileURLToPath(new URL('./contour_grabcut.py',import.meta.url)),input],
      {timeout:300000,maxBuffer:1024*1024,env:{...process.env,OPENBLAS_NUM_THREADS:'1',OMP_NUM_THREADS:'1'}});
    result=JSON.parse(stdout);
  }catch(error){result={method:'grabcut',status:'fallback',reason:'process_failed',error:String(error.message).slice(0,500)};}
  if(result.status==='applied'&&result.iou<.8)result={...result,status:'fallback',reason:'low_agreement'};
  await writeFile(path.join(dir,'result.json'),JSON.stringify(result,null,2));
  return {result,alpha:result.status==='applied'?await sharp(output).toColourspace('b-w').raw().toBuffer():null};
}
// 原图像素与 alpha 分离；蒙版只控制可见性，不声称恢复被背景混色或遮挡的内容。
// refine=true 时（规划与复核修正的提取）先用 GrabCut 吸附边缘；编辑器提交的可信轮廓按原样裁取。
export async function extractContour(job,spec,{trusted=false,assetRoot=job.dir,refine=false}={}){
  validateExtractionSpec(spec,{trusted});
  const requested=spec.output_bbox??[job.crop.x,job.crop.y,job.crop.x+job.crop.width,job.crop.y+job.crop.height],
    bounds=requested.map((v,i)=>i<2?Math.floor(v):Math.ceil(v)),[x,y,right,bottom]=bounds,width=right-x,height=bottom-y;
  if(job.canvas&&(x<0||y<0||right>job.canvas.width||bottom>job.canvas.height))throw Error('Extraction output outside source canvas');
  if(width*height>32000000)throw Error('Extraction output exceeds 32 megapixels');
  const source=await readFile(job.sourcePath??job.cropPath),sourceHash=hash(source),frame={x,y,width,height};
  const crop=await imageWindow(source,job.sourcePath?frame:{...frame,x:x-job.crop.x,y:y-job.crop.y});
  let maskBytes,alpha,refinement;
  if(spec.operation==='alpha_mask'){
    if(spec.alpha_mask.source_sha256!==sourceHash)throw Error('Extraction source hash changed');
    maskBytes=await readFile(path.join(assetRoot,'alpha_masks',spec.alpha_mask.sha256+'.png'));
    if(hash(maskBytes)!==spec.alpha_mask.sha256)throw Error('Extraction alpha mask hash mismatch');
    const meta=await sharp(maskBytes).metadata();
    if(meta.format!=='png'||meta.width!==width||meta.height!==height||meta.channels!==1)throw Error('Extraction alpha mask must be a matching grayscale PNG');
    alpha=await sharp(maskBytes).toColourspace('b-w').raw().toBuffer();
  }else{
    const svg=`<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}" viewBox="${x} ${y} ${width} ${height}"><g fill="white">${contourMarkup(spec.contour)}</g></svg>`;
    alpha=await sharp(Buffer.from(svg)).ensureAlpha().extractChannel(3).raw().toBuffer();
    if(refine&&job.sourcePath){
      const refined=await refineContour(job,spec,frame,source,sourceHash);
      refinement=refined.result;
      if(refined.alpha)alpha=refined.alpha;
    }
    maskBytes=await sharp(alpha,{raw:{width,height,channels:1}}).toColourspace('b-w').png(losslessPng).toBuffer();
  }
  const pixels=await sharp(crop).ensureAlpha().raw().toBuffer();let visible=0,partial=0;
  for(let i=0;i<alpha.length;i++){
    pixels[i*4+3]=Math.round(pixels[i*4+3]*alpha[i]/255);
    if(pixels[i*4+3])visible++;
    if(pixels[i*4+3]>0&&pixels[i*4+3]<255)partial++;
  }
  if(!visible)throw Error('Extraction mask has no visible source pixels');
  const image=await sharp(pixels,{raw:{width,height,channels:4}}).png(losslessPng).toBuffer();
  return {image,mask:maskBytes,frame,report:{version:1,eligible:true,approvalSource:trusted?'source_revision':'planning',executionStatus:'completed',method:spec.operation,
    parameters:structuredClone(spec),source_sha256:sourceHash,alpha_sha256:hash(maskBytes),output_sha256:hash(image),source_bbox:[job.crop.x,job.crop.y,job.crop.x+job.crop.width,job.crop.y+job.crop.height],output_bbox:bounds,requested_output_bbox:requested,
    diagnostics:{visiblePixels:visible,partialAlphaPixels:partial,retainedRGB:'exact',...(refinement?{refinement}:{}),checks:{subject_complete:'unverified',foreign_content_absent:'unverified',interior_alpha_correct:'unverified',edges_on_alternate_backgrounds:'unverified'}},
    limitation:'Mask clips original pixels; mixed edge colors and hidden content are not reconstructed.'}};
}
