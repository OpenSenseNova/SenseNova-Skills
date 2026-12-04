import path from 'node:path';
import {readFile,readdir} from 'node:fs/promises';
import {relative,sha256} from './core.mjs';

export async function validateFontReferences(svg,resources,directory,{legacy=false}={}){
  const aliases=new Set(Array.from(svg.matchAll(/\bfont-family=["']font-([0-9a-f]{64})["']/g),m=>m[1]));
  const declared=new Set(resources.map(r=>r.sha256));
  if(aliases.size!==declared.size||[...declared].some(hash=>!aliases.has(hash)))throw Error('Font references differ from render provenance');
  if(!legacy&&/@font-face|data:font\//i.test(svg))throw Error('Unexpected embedded font in generated SVG');
  const embedded=new Set();
  if(legacy&&svg.includes('data:font/')){
    for(const [,alias,bytes] of svg.matchAll(/@font-face\{font-family:"font-([0-9a-f]{64})";src:url\("data:font\/[^;]+;base64,([A-Za-z0-9+/=]+)"\)/g)){
      if(sha256(Buffer.from(bytes,'base64'))!==alias)throw Error('Embedded font resource hash differs');
      embedded.add(alias);
    }
    if(embedded.size!==declared.size||[...declared].some(hash=>!embedded.has(hash)))
      throw Error('Embedded font references differ from render provenance');
  }
  for(const resource of resources){
    if(!resource.file&&legacy&&embedded.has(resource.sha256))continue;
    const file=path.resolve(directory,resource.file);
    relative(directory,file);
    let bytes;
    try{bytes=await readFile(file);}
    catch(error){
      if(error.code!=='ENOENT'||!legacy)throw error;
      if(embedded.has(resource.sha256))continue;
      throw error;
    }
    if(sha256(bytes)!==resource.sha256)throw Error('Font resource hash differs');
  }
}

// 字体文件可共享，许可证、来源与布局报告按层路径交付。
export async function fontResourceFiles(directory,report,verify=true){
  const files=new Map();
  if(report.layoutFile)files.set(report.layoutFile,false);
  for(const resource of report.resources??[]){
    const font=path.resolve(directory,resource.file);
    relative(directory,font);
    if(verify&&sha256(await readFile(font))!==resource.sha256)throw Error('Cached font resource hash differs');
    files.set(resource.file,true);
    if(resource.provenance)files.set(resource.provenance,false);
    for(const entry of await readdir(path.dirname(font),{withFileTypes:true})){
      if(entry.isFile()&&!/\.(ttf|otf|woff2?)$/i.test(entry.name))
        files.set(path.join(path.dirname(resource.file),entry.name),false);
    }
  }
  for(const name of files.keys())relative(directory,path.resolve(directory,name));
  return files;
}

export function fontLicenseWarning(license) {
  return ['license_missing','license_file_missing'].includes(license?.cause)?'未取得许可正文':'许可未验证';
}
