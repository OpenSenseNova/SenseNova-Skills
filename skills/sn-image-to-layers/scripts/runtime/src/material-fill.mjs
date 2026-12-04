import {isDeepStrictEqual} from 'node:util';
import {prepareMaterial,materialMatrix} from './masked-material.mjs';
import {inkTile} from './ink-tile.mjs';
import {createHash} from 'node:crypto';
import path from 'node:path';
import {link,mkdir,readFile} from 'node:fs/promises';
import {copyArtifact,writeArtifact} from './immutable-files.mjs';
import {losslessPng} from './lossless-png.mjs';

const digest=bytes=>createHash('sha256').update(bytes).digest('hex');
const rgb=value=>typeof value==='string' && /^#[a-f0-9]{6}$/i.test(value);
export const textureFilePattern=/href="(textures\/([0-9a-f]{64})\.png)"/g;

export function normalizePattern(value) {
  if(value==null)return undefined;
  const integer=(v,min,max)=>Number.isInteger(v)&&v>=min&&v<=max;
  const valid=value.type==='sample' ? ['type','source_box','base_color','sampling_version','material_request'] : ['type','foreground','background','size_px'];
  if(Object.keys(value).some(key=>!valid.includes(key)))throw Error('Unsupported fill_pattern field');
  if(value.type==='sample'){
    const box=value.source_box, ink=value.base_color!==undefined;
    if(value.material_request!==undefined){
      if(value.sampling_version!==undefined||!isDeepStrictEqual(value.material_request,{version:1}))throw Error('Invalid material_request');
      if(ink&&!rgb(value.base_color))throw Error('Invalid fill_pattern.base_color');
      if(!Array.isArray(box)||box.length!==4||!box.every(v=>integer(v,0,100000))||!box.slice(2).every(v=>integer(v,16,2048))||box[2]*box[3]>524288)
        throw Error('material_request source_box needs page [x,y,width,height], sides 16–2048 and area <= 524288');
      return {type:'sample',source_box:[...box],...(ink?{base_color:value.base_color}:{}),material_request:{version:1}};
    }
    if(value.sampling_version!==undefined&&(value.sampling_version!==2||!ink))throw Error('Invalid fill_pattern.sampling_version');
    if(ink&&!rgb(value.base_color))throw Error('Invalid fill_pattern.base_color');
    const minimum=ink?(value.sampling_version===2?5:9):2,maximum=ink?512:96;
    if(!Array.isArray(box)||box.length!==4||!box.every(v=>integer(v,0,100000))||!box.slice(2).every(v=>integer(v,minimum,maximum)))
      throw Error(`fill_pattern.source_box needs page [x,y,width,height], integer sides ${minimum}–${maximum} px`);
    return {type:'sample',source_box:[...box],...(ink?{base_color:value.base_color}:{}),...(value.sampling_version===2?{sampling_version:2}:{})};
  }
  if(!['hatch','dots'].includes(value.type)||!integer(value.size_px,2,96)||!rgb(value.foreground)||!rgb(value.background))
    throw Error('fill_pattern needs hatch/dots, two RGB colors and integer size_px 2–96');
  return {type:value.type,foreground:value.foreground,background:value.background,size_px:value.size_px};
}

// 新模型/取样请求在入口校验；历史读取不补猜基色，未改配方的编辑继续保留旧算法身份。
export function authorPatterns(value,previous){
  const existing=[];
  const visit=(node,fn)=>{
    if(!node||typeof node!=='object')return;
    if(node.fill_pattern)fn(node);
    for(const [key,child] of Object.entries(node))if(key!=='fill_pattern')visit(child,fn);
  };
  visit(previous,node=>existing.push(normalizePattern(node.fill_pattern)));
  visit(value,node=>{
    const raw=node.fill_pattern;
    if(existing.some(old=>isDeepStrictEqual(old,raw)))return;
    if(raw.type==='sample'){
      if(raw.sampling_version!==undefined)throw Error('New sampling requests must not set sampling_version');
      node.fill_pattern=normalizePattern({...raw,material_request:{version:1}});
    }else node.fill_pattern=normalizePattern(raw);
  });
  return value;
}

export async function preparePatterns(items,job){
  const cache=new Map();
  for(const item of items){
    if(!item.fill_pattern||item.emoji)continue;
    const pattern=normalizePattern(item.fill_pattern), key=JSON.stringify(pattern);
    if(!cache.has(key)&&pattern.material_request){
      cache.set(key,await prepareMaterial(pattern,job));
    }
    if(!cache.has(key)){
      const {default:sharp}=await import('sharp');
      let tile,sampling;
      if(pattern.type==='sample'){
        const [left,top,width,height]=pattern.source_box;
        // 镜像相邻单元，使接缝处连续，保留原像素和透明度。
        const crop=sharp(job.sourcePath).extract({left,top,width,height});
        let sample;
        if(pattern.base_color){
          const pixels=await crop.toColourspace('srgb').ensureAlpha().raw().toBuffer();
          const result=inkTile(pixels,width,height,pattern.base_color,{adaptive:pattern.sampling_version===2});
          const {data,size}=result;sampling=result.sampling;
          sample=await sharp(data,{raw:{width:size,height:size,channels:4}}).png(losslessPng).toBuffer();
        }else sample=await crop.png(losslessPng).toBuffer();
        const {width:w,height:h}=await sharp(sample).metadata();
        const patch=()=>sharp(sample);
        tile=sharp({create:{width:w*2,height:h*2,channels:4,background:'#00000000'}}).composite([
          {input:sample,left:0,top:0},{input:await patch().flop().toBuffer(),left:w,top:0},
          {input:await patch().flip().toBuffer(),left:0,top:h},{input:await patch().flip().flop().toBuffer(),left:w,top:h}]);
      }else{
        const n=pattern.size_px;
        const mark=pattern.type==='dots'?`<circle cx="${n/2}" cy="${n/2}" r="${n/5}" fill="${pattern.foreground}"/>`:
          `<path d="M-${n} ${n}l${n} -${n}M0 ${n}l${n} -${n}M${n} ${n}l${n} -${n}" stroke="${pattern.foreground}" stroke-width="${n/4}"/>`;
        tile=sharp(Buffer.from(`<svg xmlns="http://www.w3.org/2000/svg" width="${n}" height="${n}"><rect width="${n}" height="${n}" fill="${pattern.background}"/>${mark}</svg>`));
      }
      const {data,info}=await tile.png(losslessPng).toBuffer({resolveWithObject:true});
      const hash=digest(data),file='textures/'+hash+'.png';
      const local=path.join(job.dir,file);
      await writeArtifact(local,data);
      if(job.textureStore){
        const shared=path.join(job.textureStore,hash+'.png');
        await mkdir(job.textureStore,{recursive:true});
        try{await link(local,shared);}
        catch(error){
          if(error.code!=='EEXIST')throw error;
          if(digest(await readFile(shared))!==hash)throw Error('Shared texture hash mismatch');
          await copyArtifact(shared,local,{share:true});
        }
      }
      cache.set(key,{sha256:hash,width:info.width,height:info.height,...(sampling?{sampling}:{})});
    }
    item.pattern_asset={...cache.get(key),...(pattern.material_request?{page_origin:[job.crop?.x??0,job.crop?.y??0]}:{})};
  }
}

export function patternDefinition(id,asset,options={}){
  const {sha256,width,height}=asset;
  const mapping=asset.texture?` data-material="masked-texture-v1" patternTransform="matrix(${materialMatrix(asset,{pageOrigin:asset.page_origin,...options}).join(' ')})"`:'';
  return `<pattern id="${id}"${mapping} patternUnits="userSpaceOnUse" width="${width}" height="${height}"><image width="${width}" height="${height}" href="textures/${sha256}.png"/></pattern>`;
}

export async function hydrateTextures(source,folder,read){
  const refs=new Map([...source.matchAll(textureFilePattern)].map(([,file,hash])=>[file,hash]));
  for(const [file,hash] of refs){
    const bytes=await read(path.join(folder,file));
    if(digest(bytes)!==hash)throw Error('Texture content differs from its SHA-256');
    source=source.replaceAll('href="'+file+'"','href="data:image/png;base64,'+bytes.toString('base64')+'"');
  }
  return source;
}
