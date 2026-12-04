import path from 'node:path';
import {constants} from 'node:fs';
import * as fs from 'node:fs/promises';
import {hostname} from 'node:os';
import {createHash,randomUUID} from 'node:crypto';

export const ownerHost=createHash('sha256').update(hostname()).digest('hex').slice(0,16);
const cloneUnavailable=new Set(['ENOTSUP','EOPNOTSUPP','ENOSYS','EINVAL','EXDEV','EPERM','EACCES']);
// AFS 上已有源文件的硬链接也可能返回 ENOENT，普通复制仍能读取。
const linkUnavailable=new Set([...cloneUnavailable,'EMLINK','ENOENT']);

// quarkfs 偶尔把 rename 报为成功却没有落到目录里（2026-11-26 案例副本只剩临时文件）。
// 发布后确认目标存在，缺失就用新的临时文件整次重写，几次仍不成才报错。
// 只查是否存在：并发写同一目标时后写者生效，按 inode 核对会把别人的合法结果当成失败。
const publishAttempts=3;

// 始终替换目录项，不能原地覆盖可能已被其他版本共享的 inode。
async function replaceFile(destination,produce,io=fs,exclusive=false,preferLink=false){
  await io.mkdir(path.dirname(destination),{recursive:true});
  for(let attempt=1;;attempt++){
    const temporary=destination+`.artifact-${ownerHost}-${process.pid}.`+randomUUID()+'.tmp';
    try{
      const mode=await produce(temporary);
      if(exclusive){
        try{await io.link(temporary,destination);}
        catch(error){
          if(!linkUnavailable.has(error.code))throw error;
          await io.copyFile(temporary,destination,constants.COPYFILE_EXCL);
        }
      }else if(preferLink){
        // 首次发布只挂入已经写完的 inode。恢复覆盖或文件系统不支持硬链接时仍原子替换。
        try{await io.link(temporary,destination);}
        catch(error){
          if(error.code!=='EEXIST'&&!linkUnavailable.has(error.code))throw error;
          await io.rename(temporary,destination);
        }
      }else await io.rename(temporary,destination);
      if(await present(destination,io))return mode;
    }
    finally{await io.rm(temporary,{force:true});}
    if(attempt===publishAttempts)
      throw Object.assign(Error(`Published file is missing after ${publishAttempts} attempts: ${destination}`),{code:'EPUBLISH'});
  }
}

async function present(destination,io){
  try{
    await io.lstat(destination);
    return true;
  }catch(error){
    if(error.code==='ENOENT')return false;
    throw error;
  }
}

const pngSignature=Buffer.from('89504e470d0a1a0a','hex');
function poolFor(destination){
  const root=process.env.LAYER_METADATA_ROOT;
  if(!root||!path.resolve(destination).startsWith(path.resolve(root)+path.sep))return null;
  return path.join(root,'.png-objects');
}
function isPng(bytes){
  return bytes instanceof Uint8Array && bytes.length>=8
    && Buffer.from(bytes.buffer,bytes.byteOffset,8).equals(pngSignature);
}

// 先固定 inode 再核对原始字节；旧目录被手工修改时不能把错误图片写给下一次调用。
async function linkMatchingPng(object,file,bytes){
  try{await fs.link(object,file);}
  catch(error){if(linkUnavailable.has(error.code))return false;throw error;}
  if(bytes.equals(await fs.readFile(file)))return true;
  await fs.unlink(file);
  return false;
}

async function writePng(file,data,pool){
  const bytes=Buffer.from(data.buffer,data.byteOffset,data.byteLength);
  const [parent,root]=await Promise.all([fs.realpath(path.dirname(file)),fs.realpath(path.dirname(pool))]);
  if(parent!==root&&!parent.startsWith(root+path.sep))return fs.writeFile(file,bytes);
  await fs.mkdir(pool,{recursive:true});
  const object=path.join(pool,createHash('sha256').update(bytes).digest('hex'));
  if(await linkMatchingPng(object,file,bytes))return 'hardlink';
  await fs.writeFile(file,bytes);
  try{await fs.link(file,object);}
  catch(error){
    if(error.code!=='EEXIST'){
      if(!linkUnavailable.has(error.code))throw error;
      return 'copy';
    }
    // 并行首写复用胜出者；损坏的索引仅替换目录项，已有历史文件保持可诊断。
    const candidate=file+'.link';
    try{
      if(await linkMatchingPng(object,candidate,bytes)){
        await fs.rename(candidate,file);
        return 'hardlink';
      }
      await replaceFile(object,tmp=>fs.link(file,tmp));
    }catch(e){if(!linkUnavailable.has(e.code))throw e;}
    finally{await fs.rm(candidate,{force:true});}
  }
  return 'copy';
}

export function writeArtifact(destination,bytes,{exclusive=false,preferLink=false}={}){
  const pool=isPng(bytes)&&poolFor(destination);
  return replaceFile(destination,file=>pool?writePng(file,bytes,pool):fs.writeFile(file,bytes),fs,exclusive,preferLink);
}

export async function prunePngObjects(root){
  const pool=path.join(root,'.png-objects');
  let entries;
  try{entries=await fs.readdir(pool);}catch(e){if(e.code==='ENOENT')return;throw e;}
  for(const name of entries){
    if(!/^[0-9a-f]{64}$/.test(name))continue;
    const file=path.join(pool,name);
    if((await fs.stat(file)).nlink===1)await fs.unlink(file);
  }
}

// 只引用已提交的不可变素材；新修正仍写独立目录，状态文件不能用链接共享。
export const referenceArtifact=(source,destination)=>replaceFile(destination,async temporary=>{
  await fs.symlink(await fs.realpath(source),temporary);
  return 'reference';
});

// 只有调用方确认不可变的资产才能共享；状态、失败与未提交修正默认独立。
export async function copyArtifact(source,destination,{share=false,io=fs}={}){
  if(path.resolve(source)===path.resolve(destination))return 'same-path';
  const pool=io===fs&&poolFor(destination);
  if(pool&&(/\.(png|cache)$/i.test(source)||/\.(png|cache)$/i.test(destination))){
    const bytes=await fs.readFile(source);
    if(isPng(bytes))return writeArtifact(destination,bytes);
  }
  return replaceFile(destination,file=>copyFile(source,file,share,io),io);
}

async function copyFile(source,temporary,share,io){
  try{await io.copyFile(source,temporary,constants.COPYFILE_FICLONE_FORCE);return 'reflink';}
  catch(error){if(!cloneUnavailable.has(error.code))throw error;await io.rm(temporary,{force:true});}
  if(share){
    try{await io.link(source,temporary);return 'hardlink';}
    catch(error){if(!linkUnavailable.has(error.code))throw error;await io.rm(temporary,{force:true});}
  }
  await io.copyFile(source,temporary);return 'copy';
}

// 复用本页已经验证的不可变快照。先确认文件版本，再固定 inode，路径被替换时回到字节校验。
export async function reuseReviewSnapshot(source,destination,verified){
  const changed=Symbol('snapshot changed');
  try{
    const before=await fs.lstat(source,{bigint:true});
    if(before.ino===0n||before.dev!==verified.dev||before.ino!==verified.ino||
        before.size!==verified.size||before.mtimeNs!==verified.mtimeNs||before.ctimeNs!==verified.ctimeNs)return false;
    // AFS 建立链接时会刷新时间戳。管线以原子替换发布修改，固定后的 inode 标识其版本。
    const matches=async file=>{
      const pinned=await fs.lstat(file,{bigint:true});
      return pinned.dev===before.dev && pinned.ino===before.ino && pinned.size===before.size;
    };
    // 新的轮次目录还没有该快照，link 只创建空缺的目录项。回放已有目录时保留原子替换。
    try{await fs.link(source,destination);}
    catch(error){
      if(error.code!=='EEXIST')throw error;
      await replaceFile(destination,async file=>{
        await fs.link(source,file);
        if(!await matches(file))throw changed;
      });
      return true;
    }
    try{
      if(await matches(destination))return true;
    }catch(error){
      await fs.unlink(destination);
      throw error;
    }
    await fs.unlink(destination);
    return false;
  }catch(error){
    if(error===changed||linkUnavailable.has(error.code))return false;
    throw error;
  }
}

// 先固定候选 inode，再核对内容；并发替换源路径不会把另一个版本写进复核快照。
export function writeSharedArtifact(destination,bytes,candidate){
  if(!candidate||(isPng(bytes)&&poolFor(destination)))return writeArtifact(destination,bytes);
  return replaceFile(destination,async file=>{
    try{
      await copyFile(await fs.realpath(candidate),file,true,fs);
      if(bytes.equals(await fs.readFile(file)))return;
      await fs.unlink(file);
    }catch(error){if(error.code!=='ENOENT')throw error;}
    await fs.writeFile(file,bytes);
  });
}

// 只有本次 CLI 已冻结的输入副本才能共享；独立规划或生成入口仍隔离外部素材。
export async function copyInput(source,destination){
  const root=process.env.LAYER_METADATA_ROOT;
  const file=await fs.realpath(source);
  const share=Boolean(root&&file.startsWith(path.resolve(root,'inputs')+path.sep));
  return copyArtifact(file,destination,{share});
}
