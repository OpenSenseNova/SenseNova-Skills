import {fontLicenseWarning} from './font-resources.mjs';
import {pathLayoutInput,placeOnPath} from './text-path-layout.mjs';
import path from 'node:path';
import {mkdir,readFile,readdir} from 'node:fs/promises';
import {hydrateTextures} from './material-fill.mjs';
import {encodeLosslessPNG} from './lossless-png.mjs';
import {isFormula} from './formula-contract.mjs';
import {layoutFormula} from './formula-svg.mjs';
import {paintFragment} from './text-paint.mjs';
import {selectionContract,selectionPaint,sourceRevision} from './text-selection.mjs';
import {prepareTextRenderInput} from './text-render-input.mjs';
import {prepareTextWindow,textWindowGeometry,textCanvasOverflow} from './text-window.mjs';
import {writeArtifact} from './immutable-files.mjs';
import {textSVG} from './text-svg.mjs';

// 局部选区拆成原生文字片段：颜色、透明度、渐变、纹理、描边、阴影/发光与下划线颜色粗细都写到片段上；
// 装饰线偏移、扩展阴影没有原生属性，整行仍由最终外观图承载（用户 2026-11-25 要求局部效果保持可编辑）。
const NATIVE_SELECTION_PAINT=new Set(['color','fill_opacity','fill_gradient','fill_pattern','stroke','text_shadow',
  'text_decoration','text_decoration_color','text_decoration_thickness_px']);
const framePoint=(frame,p)=>[frame[0]+p[0]*(frame[2]-frame[0]),frame[1]+p[1]*(frame[3]-frame[1])];
// 与 paintFragment 相同：选区渐变以整段字形外框为坐标框。
function gradientPoints(g,frame){
  if(g.type==='radial')return [...framePoint(frame,g.center),g.radius*Math.min(frame[2]-frame[0],frame[3]-frame[1])];
  return [...framePoint(frame,g.start),...framePoint(frame,g.end)];
}
export function selectionRuns(layoutLine,line,frame){
  const selections=line.selection_styles??[];
  if(!selections.length)return layoutLine;
  if(layoutLine.glyph_layout||selections.some(s=>Object.keys(s.paint).some(key=>!NATIVE_SELECTION_PAINT.has(key))
     ||s.paint.text_shadow?.some(light=>light.spread_px>0)||(s.paint.text_shadow&&line.text_shadow?.length)))return null;
  const runs=layoutLine.style_runs?.length?layoutLine.style_runs:[layoutLine];
  const characters=Array.from(line.text);
  if(runs.map(r=>r.text).join('')!==line.text)return null;
  // 嵌套选区由外到内逐属性覆盖，与最终绘制的 selectionPaint 一致。
  const ordered=[...selections].sort((a,b)=>(b.end-b.start)-(a.end-a.start));
  const paintAt=characters.map((_,i)=>ordered.filter(s=>s.start<=i&&i<s.end)
    .reduce((paint,s)=>selectionPaint(paint,s.paint,line.selection_assets?.[s.id]),{}));
  const pieces=[];let offset=0;
  for(const run of runs){
    const length=Array.from(run.text).length,changed=paintAt.slice(offset,offset+length).some(p=>Object.keys(p).length);
    if(changed&&run.decoration_bands?.length)return null;
    let start=offset;
    for(let i=offset+1;i<=offset+length;i++){
      if(i<offset+length&&JSON.stringify(paintAt[i])===JSON.stringify(paintAt[start]))continue;
      const paint=paintAt[start],piece={...run,text:characters.slice(start,i).join('')};
      if(!run.emoji&&Object.keys(paint).length){
        if(paint.color!==undefined)piece.color=paint.color;
        if(paint.fill_opacity!==undefined)piece.fill_opacity=paint.fill_opacity;
        if(paint.fill_gradient){
          Object.assign(piece,{span_gradient:paint.fill_gradient,gradient_points:gradientPoints(paint.fill_gradient,frame)});
          delete piece.pattern_asset;
        }else if(paint.pattern_asset){
          Object.assign(piece,{pattern_asset:paint.pattern_asset,span_gradient:null});
        }else if(paint.color!==undefined){
          piece.span_gradient=null;delete piece.pattern_asset;
        }
        if(paint.stroke!==undefined){
          piece.stroke=paint.stroke;
          if(paint.stroke?.gradient)piece.stroke_gradient_points=gradientPoints(paint.stroke.gradient,frame);
        }
        if(paint.text_shadow)piece.text_shadow=paint.text_shadow;
        for(const key of ['text_decoration','text_decoration_color','text_decoration_thickness_px'])
          if(paint[key]!==undefined)piece[key]=paint[key];
      }
      // 同一原片段的后续部分沿用前文自然排布，不另起定位文本框。
      if(start>offset)delete piece.x_offset;
      pieces.push(piece);start=i;
    }
    offset+=length;
  }
  return {...layoutLine,style_runs:pieces};
}

// 兼容原调用入口；类型只参与布局选择，所有内容共用 paint 和最终 PNG 出口。
export async function renderFormulaLayer(renderer,text,assessment,job,outputPath,version) {
  const started=performance.now(),input=prepareTextRenderInput(text),original={...job.crop};
  for(const line of input.lines){
    await renderer.preparePatterns([line],job);
    line.selection_assets={};
    for(const selection of line.selection_styles??[]){
      const paint={...selection.paint};await renderer.preparePatterns([paint],job);
      if(paint.pattern_asset)line.selection_assets[selection.id]=paint.pattern_asset;
    }
  }
  const ordinary=input.lines.filter(line=>!isFormula(line));
  let ordinaryReport;
  if(ordinary.length){
    const dir=path.join(job.dir,'text-layout');await mkdir(dir,{recursive:true});
    const ordinaryJob={...job,crop:{...job.crop},dir,svgPath:path.join(dir,'text.svg'),cropPath:path.join(dir,'crop.png')};
    ordinaryReport=await renderer.renderCandidate({...text,content:ordinary.map(l=>l.text).join('\n'),
      lines:ordinary.map(pathLayoutInput),inferred_ranges:[]},assessment,ordinaryJob,null,{layoutOnly:true});
  }
  if(ordinaryReport){
    for(const category of ['textures','materials','texture_masks']){
      const folder=path.join(job.dir,'text-layout',category);
      for(const name of await readdir(folder).catch(e=>{if(e.code==='ENOENT')return [];throw e;}))
        await writeArtifact(path.join(job.dir,category,name),await readFile(path.join(folder,name)));
    }
  }
  const {resources,formulas,records,pathWarnings,bounds,width,height,svg,png}=await renderer.withRenderSlot(job,
    ()=>drawFormula(input,original,ordinaryReport,job));
  const window=bounds.map((v,i)=>v+(i%2?(original.y??0):(original.x??0)));
  if(textWindowGeometry(job,window))await renderer.withRenderSlot(job,()=>prepareTextWindow(job,window));
  await writeArtifact(job.svgPath,svg);await writeArtifact(outputPath,png);
  const warnings=[...pathWarnings];
  if(job.canvas){const warning=textCanvasOverflow(job.crop,job.canvas);if(warning)warnings.push(warning);}
  for(const resource of resources)if(resource.license?.status!=='verified')warnings.push({code:'font_license_unverified',message:fontLicenseWarning(resource.license),severity:'warning',sha256:resource.sha256});
  job.validationWarnings=[...(job.validationWarnings??[]),...warnings];
  const report={sourceText:structuredClone(text),inputCrop:original,version,renderer:'unified_content_svg',modelCalls:0,resources,warnings,attempts:[],
    licenseStatus:warnings.some(w=>w.code==='font_license_unverified')?'unverified':'verified',
    formulas:formulas.map(f=>({...f,output_origin:bounds.slice(0,2),coordinate_system:'output_pixels',bounds:f.bounds.map((v,i)=>v-bounds[i%2]),baseline:f.baseline-bounds[1]})),
    contentTypes:[...new Set(input.lines.map(l=>l.content_type??'text'))],elapsedMs:Math.round(performance.now()-started),
    unifiedText:{version:1,...(input.paragraphs?{paragraphs:input.paragraphs}:{}),coordinate_system:'input_crop_pixels',output_origin:bounds.slice(0,2),lines:records,
      capabilities:{source_editable:true,selection_paint:true,pptx_native_math:records.some(r=>r.native_math?.tree),pptx_native_math_requires_export_check:true,pptx_native_text:records.some(r=>r.native_markup)}},
    png:{width,height,bytes:png.length,encoding:'lossless-smallest-of-two'}};
  await writeArtifact(path.join(job.dir,'font-render.json'),JSON.stringify(report,null,2)+'\n');
  return {...report,layoutFile:'font-render.json'};
}

async function drawFormula(input,original,ordinaryReport,job){
  const resources=(ordinaryReport?.resources??[]).map(r=>({...r,file:path.posix.join('text-layout',r.file),
    ...(r.provenance?{provenance:path.posix.join('text-layout',r.provenance)}:{})}));
  const fragments=[],formulas=[],records=[],nativeLayouts=new Map(),pathWarnings=[];let cursor=0;
  const prefix='content-'+sourceRevision(path.resolve(job.svgPath)).slice(0,12);
  for(const [index,line] of input.lines.entries()){
    let fragment,nativeMarkup,nativeMath,pathOrigin,pathBaseline,pathLayout;
    if(isFormula(line)){
      fragment=layoutFormula(pathLayoutInput(line));
      pathOrigin=fragment.bounds[0];pathBaseline=fragment.baseline;
      nativeMath=fragment.native_math;
      const {markup,native_math,...record}=fragment;formulas.push({index,line:structuredClone(line),pattern_asset:line.pattern_asset,...record});
    }else{
      const layoutLine=ordinaryReport.layout.lines[cursor];
      fragment=ordinaryReport.fragments[cursor++];
      const [dx,dy]=ordinaryReport.layout.output_bounds;
      pathOrigin=layoutLine.x+dx;pathBaseline=layoutLine.baseline+dy;
      const nativeLine=line.baseline_path||line.text_shadow?.some(s=>s.spread_px>0)?null:selectionRuns(layoutLine,line,fragment.bounds);
      if(nativeLine){
        nativeLayouts.set(index,layoutLine);
        const window=ordinaryReport.layout.output_bounds;
        const native=textSVG({lines:[nativeLine],page_origin:[(original.x??0)+dx,(original.y??0)+dy]},window[2]-window[0],window[3]-window[1],prefix+'-native-'+index);
        nativeMarkup=`<g${line.line_height_px?` data-line-height-px="${line.line_height_px}"`:""} transform="translate(${dx} ${dy})">${native.replace(/^\s*<svg\b[^>]*>([\s\S]*)<\/svg>\s*$/,'$1')}</g>`;
      }
      fragment={...fragment,bounds:fragment.bounds.map((v,i)=>v+(i%2?dy:dx)),
        units:fragment.units.map(unit=>({...unit,...(unit.decoration_geometry?{decoration_offset:[dx,dy]}:{}),bounds:unit.bounds.map((v,i)=>v+(i%2?dy:dx)),...(unit.paint_bounds?{paint_bounds:unit.paint_bounds.map((v,i)=>v+(i%2?dy:dx))}:{}),
          ...(unit.decorations?{decorations:Object.fromEntries(Object.entries(unit.decorations).map(([key,value])=>[key,{...value,bounds:value.bounds.map((v,i)=>v+(i%2?dy:dx))}]))}:{}),
          ancestors:[`<g transform="translate(${dx} ${dy})">`,...unit.ancestors]}))};
    }
    if(line.baseline_path){
      const placed=placeOnPath(fragment,line,{origin:pathOrigin,baseline:pathBaseline});
      fragment=placed.fragment;pathLayout={placements:placed.placements,warnings:placed.warnings};
      pathWarnings.push(...placed.warnings.map(w=>({...w,content_id:line.content_id})));
      nativeMath=undefined;
      if(line.baseline_path.overflow==='clip')line.selection_styles=line.selection_styles.filter(s=>fragment.units.some(u=>u.start<s.end&&u.end>s.start));
    }
    const painted=paintFragment(fragment,{...line,page_origin:[original.x??0,original.y??0]},prefix+'-'+index);
    fragments.push(painted);
    records.push({...line,...selectionContract(line),ink_bounds:fragment.bounds,effect_bounds:painted.bounds,source_map:painted.source_map,
      ...(pathLayout?{path_layout:pathLayout}:{}),...(nativeMath?{native_math:nativeMath}:{}),...(nativeMarkup?{native_markup:nativeMarkup}:{})});
  }
  // 同一竖排段落在原生表示中保持一个块，源码列作为原始证据保留。
  for(let i=0;i<records.length;i++){
    const first=records[i];
    if(!first.native_markup||!first.paragraph_id||!first.writing_mode?.startsWith('vertical'))continue;
    let end=i+1;
    while(end<records.length&&records[end].native_markup&&records[end].paragraph_id===first.paragraph_id&&records[end].writing_mode===first.writing_mode)end++;
    if(end-i<2)continue;
    const window=ordinaryReport.layout.output_bounds,[dx,dy]=window;
    const native=textSVG({lines:Array.from({length:end-i},(_,k)=>nativeLayouts.get(i+k)),page_origin:[(original.x??0)+dx,(original.y??0)+dy]},window[2]-window[0],window[3]-window[1],prefix+'-native-group-'+i);
    if(!native.includes('data-vertical-block='))continue;
    first.native_markup=`<g transform="translate(${dx} ${dy})">${native.replace(/^\s*<svg\b[^>]*>([\s\S]*)<\/svg>\s*$/,'$1')}</g>`;
    first.source_lines=records.slice(i,end).map(r=>({...r,native_markup:undefined}));
    first.text=first.source_lines.map(r=>r.text).join('\n');
    first.source_revision=sourceRevision(first.text);
    first.source_map=[];
    let offset=0;
    for(const record of first.source_lines){
      first.source_map.push(...record.source_map.map(m=>({...m,start:m.start+offset,end:m.end+offset})));
      offset+=Array.from(record.text).length+1;
    }
    for(let k=i+1;k<end;k++){delete records[k].native_markup;records[k].native_group=first.content_id;}
    i=end-1;
  }
  const boxes=[[0,0,original.width,original.height],...fragments.map(f=>f.bounds)];
  const bounds=[Math.floor(Math.min(...boxes.map(b=>b[0])))-2,Math.floor(Math.min(...boxes.map(b=>b[1])))-2,
    Math.ceil(Math.max(...boxes.map(b=>b[2])))+2,Math.ceil(Math.max(...boxes.map(b=>b[3])))+2];
  const width=bounds[2]-bounds[0],height=bounds[3]-bounds[1];
  if(width*height>32000000)throw Error('Text output exceeds 32 megapixels');
  const svg=`<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}" viewBox="0 0 ${width} ${height}"><g transform="translate(${-bounds[0]} ${-bounds[1]})">${fragments.map((f,i)=>'<g data-content-index="'+i+'">'+f.markup+'</g>').join('')}</g></svg>`;
  const png=await encodeLosslessPNG(Buffer.from(await hydrateTextures(svg,job.dir,readFile)));
  return {resources,formulas,records,pathWarnings,bounds,width,height,svg,png};
}
