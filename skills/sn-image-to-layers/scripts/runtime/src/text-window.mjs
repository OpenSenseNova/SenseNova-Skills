import path from 'node:path';
import {readFile} from 'node:fs/promises';
import {cropImage,json} from './core.mjs';

export function textCanvasOverflow(crop,canvas,inkBounds=[0,0,crop.width,crop.height]) {
  const bounds=inkBounds.map((value,i)=>value+(i%2?(crop.y??0):(crop.x??0)));
  const overflow={left:Math.max(0,-bounds[0]),top:Math.max(0,-bounds[1]),
    right:Math.max(0,bounds[2]-canvas.width),bottom:Math.max(0,bounds[3]-canvas.height)};
  if(!Object.values(overflow).some(value=>value>0))return null;
  return {code:'source_canvas_overflow',severity:'warning',bounds,canvas:[canvas.width,canvas.height],overflow,
    message:`文字超出页面（左 ${overflow.left}、上 ${overflow.top}、右 ${overflow.right}、下 ${overflow.bottom} px）；完整图层已保留，待调整。`};
}

export function translateText(text,dx,dy) {
  if(!text)return text;
  return {...text,lines:text.lines?.map(line=>({...line,
    ...(line.line_layouts?{line_layouts:line.line_layouts.map(r=>({...r,x:r.x+dx,baseline_y:r.baseline_y+dy}))}:{}),
    bbox:[line.bbox[0]+dx,line.bbox[1]+dy,...line.bbox.slice(2)],
    ...(line.ink_bbox?{ink_bbox:[line.ink_bbox[0]+dx,line.ink_bbox[1]+dy,...line.ink_bbox.slice(2)]}:{}),
    ...(line.baseline_y!=null?{baseline_y:line.baseline_y+dy}:{})}))};
}

// Only the viewport origin changes; source coordinates of every glyph stay fixed.
export function textWindowGeometry(job,bounds) {
  const x=job.crop.x??0,y=job.crop.y??0;
  const before=[x,y,x+job.crop.width,y+job.crop.height];
  if(!Array.isArray(bounds)||bounds.length!==4||!bounds.every(Number.isSafeInteger)
    ||bounds[2]<=bounds[0]||bounds[3]<=bounds[1]||(bounds[2]-bounds[0])*(bounds[3]-bounds[1])>32_000_000
    ||bounds[0]>before[0]||bounds[1]>before[1]||bounds[2]<before[2]||bounds[3]<before[3])throw Error('Invalid text output bounds');
  if(JSON.stringify(bounds)===JSON.stringify(before))return null;
  const crop={...job.crop,x:bounds[0],y:bounds[1],width:bounds[2]-bounds[0],height:bounds[3]-bounds[1]};
  if(crop.target_bbox)crop.target_bbox=[crop.target_bbox[0]+before[0]-bounds[0],crop.target_bbox[1]+before[1]-bounds[1],...crop.target_bbox.slice(2)];
  const textWindow={version:1,policy:'text_ink_bounds',before:job.textWindow?.before??before,bounds};
  return {crop,textWindow,...(job.geometry?{geometry:{...job.geometry,output_bounds:bounds,text_window:textWindow}}:{})};
}

export async function prepareTextWindow(job,bounds) {
  const next=textWindowGeometry(job,bounds);
  if(!next)return;
  const {crop,textWindow}=next;
  const dx=crop.x-(job.crop.x??0),dy=crop.y-(job.crop.y??0);
  const boundaryPadding=job.sourcePath?await cropImage(await readFile(job.sourcePath),crop,job.canvas,job.cropPath):job.boundaryPadding;
  Object.assign(job,next,{boundaryPadding});
  if(job.placement)job.placement={x:job.placement.x+dx,y:job.placement.y+dy};
  if(job.sourcePath) {
    const file=path.join(job.dir,'meta.json');
    let saved={};try{saved=JSON.parse(await readFile(file,'utf8'));}catch(error){if(error.code!=='ENOENT')throw error;}
    await json(file,{...saved,...job.meta,crop,geometry:job.geometry,textWindow,boundaryPadding});
  }
}
