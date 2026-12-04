import {writeArtifact} from './immutable-files.mjs';
import {liteAdaptor} from 'mathjax-full/js/adaptors/liteAdaptor.js';
import {encodeLosslessPNG} from './lossless-png.mjs';
import {hydrateTextures} from './material-fill.mjs';
import path from 'node:path';
import {readFile,writeFile,mkdir,readdir} from 'node:fs/promises';
import {createHash} from 'node:crypto';
import {PlannedFontRenderer} from './planned-font-renderer.mjs';
import {validatePlannedTextLayout} from './planned-text-contract.mjs';
import {authorPatterns} from './material-fill.mjs';
import {vectorAsset,renderVector} from './vector-svg.mjs';
import {extractContour} from './contour-extraction.mjs';
const sha=bytes=>createHash('sha256').update(bytes).digest('hex');

// 编辑器传入受控目录和已验证的源，候选完整生成后才由保存事务切换场景。
export async function renderSourceRevision(request){
  const {dir,kind,document,crop,sourcePath,fontsDir,canvas}=request;
  await mkdir(dir,{recursive:true});
  const job={dir,materialOverrides:request.materialOverrides,crop:{...crop},canvas,sourcePath,svgPath:path.join(dir,'layer.svg'),cropPath:path.join(dir,'crop.png'),python:process.env.TEXT_PYTHON};
  const output=path.join(dir,'output.png');let report,frame,editableKind,producer;
  if(kind==='text'){
    const text=structuredClone(document);authorPatterns(text,request.previous);
    validatePlannedTextLayout(text);
    const renderer=new PlannedFontRenderer({fontsDir,python:process.env.TEXT_PYTHON});
    report=await renderer.renderCandidate(text,{},job,output,{unified:true});
    frame=job.crop;editableKind='content';producer='text_svg';
  }else if(kind==='vector'){
    if(typeof document!=='string'||document.length>2000000)throw Error('Invalid SVG source');
    const source=path.join(dir,'source.svg');await writeFile(source,document);
    report=await vectorAsset('validate',source,crop,{output:job.svgPath});
    await renderVector(job.svgPath,output);frame=crop;editableKind='geometry';producer='vector_svg';
  }else if(kind==='content_slice'){
    const adaptor=liteAdaptor(),parsed=adaptor.parse(await readFile(request.sourceSvg,'utf8'),'text/html'),root=adaptor.firstChild(adaptor.body(parsed));
    const outer=adaptor.childNodes(root).find(n=>adaptor.kind(n)==='g'),selected=new Map(request.indices.map((i,j)=>[String(i),String(j)]));
    if(!outer)throw Error('Missing content SVG group');
    for(const node of [...adaptor.childNodes(outer)]){
      const index=adaptor.getAttribute(node,'data-content-index');
      if(index===undefined)continue;
      if(!selected.has(index))adaptor.remove(node);else adaptor.setAttribute(node,'data-content-index',selected.get(index));
    }
    const svg=adaptor.outerHTML(root);await writeFile(job.svgPath,svg);
    await writeArtifact(output,await encodeLosslessPNG(Buffer.from(await hydrateTextures(svg,dir,readFile))));
    frame=crop;editableKind='content';producer='text_svg';
    report={...request.content,lines:request.indices.map(i=>request.content.lines[i])};
  }else if(kind==='extraction'){
    const extracted=await extractContour(job,document,{trusted:true});
    await writeArtifact(output,extracted.image);await writeArtifact(path.join(dir,'extraction-alpha.png'),extracted.mask);
    report=extracted.report;frame=extracted.frame;editableKind='transform';producer='direct_extract';
  }else throw Error('Unsupported source revision kind');
  await writeFile(path.join(dir,'source-edit.json'),JSON.stringify({version:1,kind,document,inputCrop:crop,source_sha256:sourcePath?sha(await readFile(sourcePath)):null},null,2));
  const files=[];
  async function collect(folder){
    for(const e of await readdir(folder,{withFileTypes:true})){
      const file=path.join(folder,e.name);
      if(e.isDirectory())await collect(file);
      else if(e.isFile())files.push({file:path.relative(dir,file).split(path.sep).join('/'),sha256:sha(await readFile(file))});
    }
  }
  await collect(dir);
  return {kind,document:kind==='text'?report.sourceText:document,report,frame,editableKind,producer,files,image:'output.png',svg:kind==='extraction'?null:'layer.svg'};
}
if(process.argv[1]===new URL(import.meta.url).pathname){
  try{
    let input='';for await(const chunk of process.stdin)input+=chunk;
    console.log(JSON.stringify({ok:true,...await renderSourceRevision(JSON.parse(input))}));
  }catch(error){console.log(JSON.stringify({ok:false,error:error.message}));process.exitCode=1;}
}
