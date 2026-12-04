import {poolRequest,poolGrant,release,poolLimit} from './page-timeline.mjs';
import {withLocalPool} from './runtime-metadata.mjs';
import {followBatchLimit} from './resource-gate.mjs';
import {writeArtifact} from './immutable-files.mjs';
import {losslessPng} from './lossless-png.mjs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {writeFile, rename, mkdir} from 'node:fs/promises';
import {createHash} from 'node:crypto';
import sharp from 'sharp';

export const ROOT=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'..');
export const sha256=b=>createHash('sha256').update(b).digest('hex');
export const ms=()=>performance.now();
export const elapsed=t=>Math.round(ms()-t);
export async function json(file,data){await mkdir(path.dirname(file),{recursive:true});await writeFile(file+'.tmp',JSON.stringify(data,null,2)+'\n');await rename(file+'.tmp',file);}
export function relative(root,file){const r=path.relative(root,file);if(r.startsWith('..')||path.isAbsolute(r))throw Error('Output escapes run directory');return r.split(path.sep).join('/');}

// Symmetric integer padding keeps the original center EXACTLY unchanged.
export function expand(box,factor=1){
  const [x1,y1,x2,y2]=box;
  if(!box.every(Number.isInteger)||x2<=x1||y2<=y1||factor<1)throw Error('Invalid pixel box or expansion');
  const px=Math.max(0,Math.ceil((x2-x1)*(factor-1)/2-1e-9)),py=Math.max(0,Math.ceil((y2-y1)*(factor-1)/2-1e-9));
  return {x:x1-px,y:y1-py,width:x2-x1+2*px,height:y2-y1+2*py,target_bbox:[px,py,x2-x1,y2-y1],padding_per_side:[px,py]};
}
export async function cropImage(source,box,canvas,output){
  const x=Math.max(0,box.x),y=Math.max(0,box.y),right=Math.min(canvas.width,box.x+box.width),bottom=Math.min(canvas.height,box.y+box.height);
  if(right<=x||bottom<=y)throw Error('Box does not intersect source');
  const region=await sharp(source).extract({left:x,top:y,width:right-x,height:bottom-y}).png(losslessPng).toBuffer();
  const bytes=await sharp({create:{width:box.width,height:box.height,channels:3,background:'#ffffff'}}).composite([{input:region,left:x-box.x,top:y-box.y}]).png(losslessPng).toBuffer();
  await writeArtifact(output,bytes);
  return {left:x-box.x,top:y-box.y,right:box.x+box.width-right,bottom:box.y+box.height-bottom};
}
export class Semaphore {
  constructor(limit,resource,timingResource=resource){this.timingResource=timingResource;this.resource=resource;this.limit=limit;this.active=0;this.peak=0;this.waiters=[];followBatchLimit(this,resource);}
  setLimit(limit){
    poolLimit(this,this.limit,limit);
    this.limit=limit;
    while(this.waiters.length&&this.active<this.limit){
      this.active++;
      this.waiters.shift()();
    }
  }
  async use(fn){
    const admission=this.timingResource?poolRequest(this,this.timingResource,this.limit):undefined;
    const queued=ms();
    const contended=this.active>=this.limit;
    if(contended)await new Promise(r=>this.waiters.push(r));else this.active++;
    this.peak=Math.max(this.peak,this.active);
    poolGrant(admission,contended?Math.round((ms()-queued)*1000):0);
    const waitMs=elapsed(queued);
    try{return await (this.resource?withLocalPool(this.resource,contended?waitMs:0,()=>fn(waitMs)):fn(waitMs));}finally{release(admission);this.active--;this.setLimit(this.limit);}
  }
}
