import {spawn} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import path from 'node:path';
import {readFile} from 'node:fs/promises';
import {createHash} from 'node:crypto';
import {writeArtifact,copyArtifact} from './immutable-files.mjs';
const hash=data=>createHash('sha256').update(data).digest('hex');

export function materialCall(request,job={}){
  return new Promise((resolve,reject)=>{
    const child=spawn(job.texturePython??process.env.TEXTURE_MATERIAL_PYTHON??job.python??process.env.TEXT_PYTHON??'python3',
      [fileURLToPath(new URL('./masked_material.py',import.meta.url))],{stdio:['pipe','pipe','pipe']});
    const out=[],err=[];let length=0;
    const timer=setTimeout(()=>{child.kill();reject(Error('Texture material timed out'));},120000);
    child.on('error',error=>{clearTimeout(timer);reject(error);});
    child.stdout.on('data',data=>{length+=data.length;if(length>16*1024*1024){child.kill();reject(Error('Texture material response too large'));}else out.push(data);});
    child.stderr.on('data',data=>err.push(data));
    child.on('close',code=>{clearTimeout(timer);try{
      const result=JSON.parse(Buffer.concat(out));
      if(code||!result.ok)throw Error(result.error??Buffer.concat(err).toString());
      resolve(result);
    }catch(error){reject(Error('Texture material: '+error.message+(out.length?'':Buffer.concat(err).toString())));}});
    child.stdin.on('error',()=>{});child.stdin.end(JSON.stringify(request));
  });
}

export async function prepareMaterial(pattern,job){
  const override=job.materialOverrides?.find(item=>JSON.stringify(item.source_box)===JSON.stringify(pattern.source_box));
  const source=path.resolve(job.sourcePath),request=JSON.stringify(override?[pattern,{source_box:override.source_box,mask_sha256:override.mask_sha256,source_sha256:override.source_sha256}]:pattern);
  // 请求缓存只索引固定材质；每次读取仍核验来源、掩膜、资产及公共配方键。
  const sourceHash=hash(await readFile(source)),requestHash=hash(Buffer.from(sourceHash+'\n'+request));
  const file=path.join(job.dir,'materials',requestHash+'.json');
  let saved;
  try{saved=JSON.parse(await readFile(file,'utf8'));}catch(error){if(error.code!=='ENOENT')throw error;}
  const result=await materialCall(saved?{operation:'validate',source,texture:saved.texture,
    asset:path.join(job.dir,'textures',saved.texture.asset_sha256+'.png'),mask:path.join(job.dir,'texture_masks',saved.texture.mask_sha256+'.png')}:
    {operation:'prepare',source,source_box:pattern.source_box,foreground:pattern.base_color,...(override?{donor_mask:override.maskFile,mask_sha256:override.mask_sha256,source_sha256:override.source_sha256}:{})},job);
  if(JSON.stringify(result.texture.source_box)!==JSON.stringify(pattern.source_box))throw Error('Material source_box differs from request');
  if(saved&&saved.recipe_key!==result.recipe_key)throw Error('Material recipe changed; explicit resampling required');
  const {texture,recipe_key,stats}=result;
  const assetFile=path.join(job.dir,'textures',texture.asset_sha256+'.png');
  if(!saved)await writeArtifact(assetFile,Buffer.from(result.png,'base64'));
  if(job.textureStore){
    const shared=path.join(job.textureStore,texture.asset_sha256+'.png');
    try{if(hash(await readFile(shared))!==texture.asset_sha256)throw Error('Shared texture hash mismatch');}
    catch(error){if(error.code!=='ENOENT')throw error;await copyArtifact(assetFile,shared,{share:true});}
    await copyArtifact(shared,assetFile,{share:true});
  }
  if(!saved)await writeArtifact(path.join(job.dir,'texture_masks',texture.mask_sha256+'.png'),Buffer.from(result.mask_png,'base64'));
  if(!saved)await writeArtifact(file,JSON.stringify({request:pattern,texture,recipe_key,stats},null,2)+'\n');
  return {sha256:texture.asset_sha256,width:texture.width,height:texture.height,texture,recipe_key,
    material_file:path.posix.join('materials',requestHash+'.json'),mask_file:'texture_masks/'+texture.mask_sha256+'.png'};
}

export const multiply=(a,b)=>[a[0]*b[0]+a[2]*b[1],a[1]*b[0]+a[3]*b[1],a[0]*b[2]+a[2]*b[3],a[1]*b[2]+a[3]*b[3],a[0]*b[4]+a[2]*b[5]+a[4],a[1]*b[4]+a[3]*b[5]+a[5]];
export function materialMatrix(asset,{pageOrigin=[0,0],transform=[1,0,0,1,0,0]}={}){
  const {origin,scale}=asset.texture.mapping,[a,b,c,d,e,f]=transform,det=a*d-b*c;
  if(!Number.isFinite(det)||Math.abs(det)<1e-10)throw Error('Singular material target transform');
  return multiply([d/det,-b/det,-c/det,a/det,(c*f-d*e)/det,(b*e-a*f)/det],
    [scale[0],0,0,scale[1],origin[0]-pageOrigin[0],origin[1]-pageOrigin[1]]);
}
