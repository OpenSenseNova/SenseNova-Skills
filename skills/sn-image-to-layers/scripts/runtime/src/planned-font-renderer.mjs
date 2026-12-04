import {branch,after} from './page-timeline.mjs';
import {withResourceGate} from './resource-gate.mjs';
import {preparePatterns} from './material-fill.mjs';
import {isFormula} from './formula-contract.mjs';
import {renderFormulaLayer} from './formula-layer.mjs';
import {metadataEnvironment, metadataContext, withStage} from './runtime-metadata.mjs';
import path from 'node:path';
import {execFile} from 'node:child_process';
import {mkdir,readFile,stat} from 'node:fs/promises';
import {createHash} from 'node:crypto';
import {fileURLToPath} from 'node:url';
import {prepareTextRenderInput} from './text-render-input.mjs';
import {displayText} from './text-display.mjs';
import {splitEmojiRuns} from './emoji-text.mjs';
import {validateFontReferences,fontLicenseWarning} from './font-resources.mjs';
import {textSVG} from './text-svg.mjs';
import {Semaphore} from './core.mjs';
import {prepareTextWindow,textWindowGeometry,textCanvasOverflow} from './text-window.mjs';
import {copyArtifact,writeArtifact,reuseReviewSnapshot} from './immutable-files.mjs';
import {resolveFontsDir} from './font-paths.mjs';

export const PLANNED_FONT_VERSION=31;
const root=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'..');
const normalized=s=>s.toLowerCase().replace(/[^\p{L}\p{N}]/gu,'');
const substitutions=JSON.parse(await readFile(new URL('../fonts/substitutions.json',import.meta.url),'utf8')).groups;
const spans=text=>text.lines.flatMap(line=>line.style_runs);
const digest=bytes=>createHash('sha256').update(bytes).digest('hex');

const graphemes=new Intl.Segmenter('und',{granularity:'grapheme'});
const symbolFamilies=['Noto Sans Symbols','Noto Sans Symbols 2','DejaVu Sans','Noto Sans','DejaVu Sans Mono','Noto Sans CJK SC'].flatMap(family=>{
  const aliases=substitutions.find(group=>group.families.some(name=>normalized(name)===normalized(family)))?.families??[];
  return [family,...aliases.filter(name=>normalized(name)!==normalized(family))];
});
const textUnits=content=>content.match(/[^\ufe00-\ufe0f\u{e0100}-\u{e01ef}][\ufe00-\ufe0f\u{e0100}-\u{e01ef}]|./gsu)??[];
function covers(font,unit) {
  const [base,selector]=Array.from(unit);
  if(!selector&&/\s/u.test(base))return true;
  const point=base.codePointAt(0);
  const ranges=selector?(font.variation_sequences?.[selector.codePointAt(0)]??[]):font.coverage;
  return ranges.some(([lo,hi])=>lo<=point&&point<=hi);
}
const fallbackGlyph=segment=>Array.from(segment).length===1&&!/\p{Emoji_Presentation}/u.test(segment)
  &&(/^[\p{S}\p{P}]$/u.test(segment)||/^[\u2070-\u209f\u00b2\u00b3\u00b9]$/u.test(segment)&&/^\p{N}$/u.test(segment));
const standaloneSymbols=content=>new Set([...graphemes.segment(content)].map(s=>s.segment).filter(fallbackGlyph));
const requiredContent=content=>[...graphemes.segment(content)].map(s=>s.segment).filter(s=>!fallbackGlyph(s)).join('');
function characterKey(content) {
  const units=[...new Set(textUnits(content))].sort();
  return units.some(unit=>Array.from(unit).length>1)?units:units.join('');
}

export function validateEffectReferences(svg) {
  const ids=new Set([...String(svg).matchAll(/\sid="([^"]+)"/g)].map(match=>match[1]));
  for(const [,id] of String(svg).matchAll(/url\(#([^)]+)\)/g))if(!ids.has(id))throw Error('Text effect reference is missing: '+id);
}

export function plannedFontConfig(input={}) {
  const setting=process.env.FONT_SYSTEM_ENABLED?.trim().toLowerCase();
  if(setting && !['true','false'].includes(setting))throw Error('Invalid FONT_SYSTEM_ENABLED');
  const desktop=process.env.LAYER_BOX_LAYOUT!=='1' && Boolean(['darwin','win32'].includes(process.platform) ||
    process.env.LAYER_OFFICE_CONFIG_FILE);
  const config={systemFonts:input.systemFonts??(setting?setting==='true':desktop),usageDir:input.usageDir,python:input.python??process.env.TEXT_PYTHON??'python3',
    fontsDir:resolveFontsDir(input.fontsDir),
    emojiFontFile:input.emojiFontFile??process.env.EMOJI_FONT_FILE,
    fontTimeoutMs:Number(input.fontTimeoutMs??process.env.FONT_TIMEOUT_MS??900000),
    fontConcurrency:Number(input.fontConcurrency??process.env.FONT_RENDER_CONCURRENCY??16)};
  if(!Number.isSafeInteger(config.fontTimeoutMs)||config.fontTimeoutMs<1000||config.fontTimeoutMs>3600000)throw Error('Invalid font timeout');
  if(!Number.isSafeInteger(config.fontConcurrency)||config.fontConcurrency<1)throw Error('Invalid font concurrency');
  return config;
}

function worker(request,config) {
  return withStage(({index:'font_lookup',resolve:'font_lookup',alternatives:'font_candidates',render:'text_render'})[request.operation]??'font_lookup',{},()=>new Promise((resolve,reject)=>{
    const child=execFile(config.python,[path.join(root,'scripts/planned-font-worker.py')],
      {env:{...process.env,...metadataEnvironment(),...(config.usageDir?{LAYER_USAGE_DIR:config.usageDir}:{})},timeout:config.fontTimeoutMs,maxBuffer:16*1024*1024},(error,stdout,stderr)=>{
        if(error){
          if(error.killed)return reject(Error('font_operation_timeout',{cause:error}));
          const reason=[error.code,error.signal,stderr.trim().slice(-1500)].filter(Boolean).join(' ');
          return reject(Error(`font_worker_failed: ${config.python}: ${reason||error.message}`,{cause:error}));
        }
        try {const value=JSON.parse(stdout);if(!value.ok)throw Object.assign(Error(value.reason),{fontTrace:value.trace,details:value.details});resolve(value);}
        catch(error){reject(error);}
      });
    child.stdin.on('error',()=>{});child.stdin.end(JSON.stringify(request));
  }));
}

function matches(resource,style,content) {
  const weights=resource.axes.wght??[resource.weight,resource.weight,resource.weight];
  return (resource.matching_names??resource.names).some(name=>normalized(name)===normalized(style.font_family))
    &&weights[0]<=style.font_weight&&weights[2]>=style.font_weight&&resource.italic===(style.font_style==='italic')
    &&textUnits(content).every(unit=>covers(resource,unit));
}

// One instance per run shares font lookups. Layout and source geometry remain per layer.
export class PlannedFontRenderer {
  constructor(config={}) {this.config=plannedFontConfig(config);this.lookups=new Map();this.familyQueues=new Map();this.resourceLookups=new Map();this.pageFonts=new WeakMap();this.fontPreparation=new Semaphore(this.config.fontConcurrency,undefined,'font_prepare');this.renderSlots=new Semaphore(this.config.fontConcurrency,'render');}
  lookupWorker(request,config){
    if(['index','resolve','alternatives'].includes(request.operation)&&config.usageDir)
      request={...request,system_cache:path.join(config.usageDir,'.system-fonts')};
    return this.fontPreparation.use(()=>worker(request,config));
  }
  withRenderSlot(job,fn){
    return this.renderSlots.use(()=>withResourceGate('RENDER',fn,job));
  }
  preparePatterns(items,job){
    if(items.some(item=>item.fill_pattern&&!item.emoji))
      return this.withRenderSlot(job,()=>preparePatterns(items,job));
  }
  async packageFont(info,job){
    const name=path.basename(info.file), packaged=path.posix.join('fonts',info.sha256,name);
    const destination=path.join(job.dir,packaged),dir=path.dirname(destination);
    const page=job.canvas??job;
    if(!this.pageFonts.has(page))this.pageFonts.set(page,new Map());
    const assets=this.pageFonts.get(page),licenses=[];
    if(info.source==='fixed_emoji')licenses.push(['Twemoji-LICENSE.md',path.join(root,'fonts/Twemoji-LICENSE.md')]);
    if(info.license_filename)licenses.push([info.license_filename,info.license_file||path.join(path.dirname(info.file),info.license_filename)]);
    const identities=await Promise.all(licenses.map(async([name,file])=>{
      const v=await stat(file,{bigint:true});
      return [name,file,String(v.dev),String(v.ino),String(v.size),String(v.mtimeNs),String(v.ctimeNs)];
    }));
    const key=JSON.stringify([info.file,info.sha256,identities,info.provenance]);
    const verifyCopy=async()=>{
      await copyArtifact(info.file,destination,{share:true});
      const version=await stat(destination,{bigint:true});
      if(digest(await readFile(destination))!==info.sha256)throw Error('Font resource hash differs');
      return {file:destination,version};
    };
    let pending=assets.get(key);
    const first=!pending;
    if(first){
      pending=branch('font_package',async()=>({anchor:await verifyCopy(),
        licenses:await Promise.all(licenses.map(async([name,file])=>[name,await readFile(file)]))}));
      assets.set(key,pending);
      pending.catch(()=>{if(assets.get(key)===pending)assets.delete(key);});
    }
    const bundle=await after(pending);
    if(!first){
      const anchor=bundle.anchor;
      await mkdir(dir,{recursive:true});
      if(destination===anchor.file || await reuseReviewSnapshot(anchor.file,destination,anchor.version)){
        const current=await stat(destination,{bigint:true}).catch(error=>{if(error.code!=='ENOENT')throw error;});
        const fields=['dev','ino','size','mtimeNs'];
        if(destination===anchor.file)fields.push('ctimeNs');
        if(current&&current.ino!==0n&&fields.every(key=>current[key]===anchor.version[key]))
          bundle.anchor={file:destination,version:current};
        else bundle.anchor=await verifyCopy();
      }else bundle.anchor=await verifyCopy();
    }
    for(const [name,bytes] of bundle.licenses)await writeArtifact(path.join(dir,name),bytes,{preferLink:true});
    await writeArtifact(path.join(dir,'source.json'),JSON.stringify(info.provenance,null,2)+'\n',{preferLink:true});
    return {...info,file:destination,packaged_file:packaged};
  }
  async index() {
    this.indexPromise??=branch('font_index',()=>this.lookupWorker({operation:'index',root:this.config.fontsDir},this.config).then(({result})=>
      this.config.systemFonts?result.filter(font=>font.editable_embedding!==false):result));
    return after(this.indexPromise);
  }
  async systemFaces(family) {
    this.systemIndex??=branch('font_index',async()=>{
      const {result}=await this.lookupWorker({operation:'system-index'},this.config),index=new Map();
      for(const face of result)for(const name of new Set(face.names.map(normalized))){
        if(!index.has(name))index.set(name,[]);
        index.get(name).push({file:face.file,index:face.index});
      }
      return index;
    });
    return (await after(this.systemIndex)).get(normalized(family))??[];
  }
  async systemRequest(family) {
    if(!this.config.systemFonts)return {};
    return {system_faces:await this.systemFaces(family),
      system_cache:path.join(this.config.usageDir??this.config.fontsDir,'.system-fonts')};
  }
  fetchResource(style,timeoutMs,content='') {
    const key=JSON.stringify([style.font_family,style.font_weight,style.font_style,characterKey(content)]);
    if(!this.resourceLookups.has(key)){
      const pending=branch('font_resource',async()=>this.lookupWorker({
        operation:'resolve',root:this.config.fontsDir,family:style.font_family,
        weight:style.font_weight,style:style.font_style,content,...await this.systemRequest(style.font_family),
      },{...this.config,fontTimeoutMs:timeoutMs}));
      this.resourceLookups.set(key,pending);
    }
    return after(this.resourceLookups.get(key));
  }
  async resolve(style,content,timeoutMs=this.config.fontTimeoutMs,allowGlyphFallback=false) {
    const key=JSON.stringify([style.font_family,style.font_weight,style.font_style,characterKey(content),allowGlyphFallback]);
    if(!this.lookups.has(key)){

      const previous=this.familyQueues.get(normalized(style.font_family));
      const pending=branch('font_lookup',async()=>{
        if(previous)await after(previous).catch(()=>{});
        const deadline=Date.now()+timeoutMs;
        const indexed=await this.index(),group=substitutions.find(group=>group.families.some(f=>normalized(f)===normalized(style.font_family))),
          alternatives=(group?.families??[]).filter(f=>normalized(f)!==normalized(style.font_family));
        const selected=(info,family)=>({...info,requested_font_family:style.font_family,
          font_substitution:normalized(family)===normalized(style.font_family)?null:{rule:group.id,kind:group.kind,requested:style.font_family,actual:info.family}});
        // Only documented metric/region substitutions, never an arbitrary generic font.
        const localFirst=this.config.systemFonts?[style.font_family]:[style.font_family,...alternatives];
        for(const family of localFirst){
          const candidate={...style,font_family:family},local=indexed.find(resource=>matches(resource,candidate,content));
          if(local)return selected(local,family);
        }
        const required=allowGlyphFallback?requiredContent(content):content;
        if(required!==content)for(const family of localFirst){
          const local=indexed.find(resource=>matches(resource,{...style,font_family:family},required));
          if(local)return selected(local,family);
        }
        let last;
        // 首选穷尽后先查项目中登记的替代字面，联网最多再试一个登记别名。
        for(const family of [style.font_family,...alternatives.slice(0,1)]){
          if(family!==style.font_family && this.config.systemFonts){
            for(const alias of alternatives){
              const local=indexed.find(resource=>matches(resource,{...style,font_family:alias},required));
              if(local)return selected(local,alias);
            }
          }
          const remaining=deadline-Date.now();if(remaining<=0)throw Error('font_operation_timeout');
          try {
            const result=await this.fetchResource({...style,font_family:family},remaining,required);
            if(!matches(result.result,{...style,font_family:family},''))throw Error('font_identity_mismatch');
            const missing=[...new Set(textUnits(required).filter(unit=>!covers(result.result,unit)).map(unit=>Array.from(unit).at(-1)))];
            if(missing.length)throw Object.assign(Error('missing_glyphs'),{details:{family,characters:missing,codepoints:missing.map(c=>'U+'+c.codePointAt(0).toString(16).toUpperCase().padStart(4,'0'))}});
            indexed.push(result.result);return selected(result.result,family);
          }catch(error){last=error;}
        }
        throw last;
      });
      this.familyQueues.set(normalized(style.font_family),pending);this.lookups.set(key,pending);
      pending.catch(()=>{if(this.lookups.get(key)===pending)this.lookups.delete(key);});
    }
    return after(this.lookups.get(key));
  }
  resolveEmoji() {
    if(!this.emojiPromise){
      const pending=branch('font_emoji',()=>this.lookupWorker({operation:'emoji',root:this.config.fontsDir,file:this.config.emojiFontFile},this.config).then(value=>value.result));
      this.emojiPromise=pending;pending.catch(()=>{if(this.emojiPromise===pending)this.emojiPromise=null;});
    }
    return after(this.emojiPromise);
  }
  async render(text,assessment,job,outputPath) {
    return withStage('text_reconstruction',job,()=>this.renderCandidate(text,assessment,job,outputPath));
  }
  async renderCandidate(text,assessment,job,outputPath,{layoutOnly=false,unified=false}={}) {
    if(!layoutOnly&&(unified||text.lines?.some(line=>line.line_height_px||line.baseline_path||line.text?.includes('\n')||isFormula(line)||line.selection_styles?.length||line.text_shadow?.some(s=>s.spread_px>0))))
      return renderFormulaLayer(this,text,assessment,job,outputPath,PLANNED_FONT_VERSION);
    const started=performance.now(),original=splitEmojiRuns(displayText(prepareTextRenderInput(text))),attempts=[],resolvedStyles=new Map();
    const originalSpans=spans(original);
    await this.preparePatterns(originalSpans,{...job,python:this.config.python});

    await mkdir(job.dir,{recursive:true});
    const count=1+Math.max(0,...originalSpans.map(span=>span.visual_font_candidates.length));
    const rounds=Array.from({length:count+1},(_,round)=>({round,combination:round===count})),nearbyStyles=new Map();
    let lastError,selected;
    for(let attempt=0;attempt<rounds.length;attempt++){
      const {round,combination,nearbyIndex}=rounds[attempt],nearby=nearbyIndex!==undefined;
      const slot=nearby?`nearby:${round}:${nearbyIndex}`:String(round);
      if(combination&&(resolvedStyles.size!==originalSpans.length||new Set([...resolvedStyles.values()].map(s=>s.slot)).size<2))break;
      const candidate=structuredClone(original),fonts={},bound=new Map();
      const packageFont=async(info,key)=>{
        if(fonts[key])return;
        fonts[key]=await this.fontPreparation.use(()=>this.packageFont(info,job));
      };
      try {
        for(const span of spans(candidate))if(round&&!combination&&span.visual_font_candidates[round-1])Object.assign(span,span.visual_font_candidates[round-1]);
        if(nearby)spans(candidate).forEach((span,index)=>{
          const choice=nearbyStyles.get(round)?.get(index)?.[nearbyIndex];
          if(choice){
            const {resource,score,changes,...style}=choice,requested=span.font_family;Object.assign(span,style);
            bound.set(index,{...resource,requested_font_family:requested,
              font_substitution:{kind:'nearby_attributes',changes,requested,actual:resource.family}});
          }
        });
        let index=0;
        for(const line of candidate.lines){
          if(combination){
            const choices=line.style_runs.map(()=>{const choice=resolvedStyles.get(index);bound.set(index++,choice.resource);return choice;});
            if(new Set(choices.map(choice=>choice.skew)).size>1)throw Error('candidate_inline_transform_conflict');
            line.skew_x_deg=choices[0].skew;
            line.style_runs=choices.map(choice=>structuredClone(choice.span));
          }else if(round&&line.visual_font_candidates[round-1]?.skew_x_deg!=null)line.skew_x_deg=line.visual_font_candidates[round-1].skew_x_deg;
        }
        const groups=new Map();index=0;
        for(const line of candidate.lines){
          for(const span of line.style_runs){
            const resource=bound.get(index);
            span.font_key=span.emoji?'fixed_emoji':JSON.stringify([span.font_family,span.font_weight,span.font_style,...(resource?[resource.sha256]:[])]);
            const group=groups.get(span.font_key)??{span,resource,content:'',choices:[]};
            group.content+=span.text;
            group.choices.push({index:index++,span,skew:line.skew_x_deg,slot,nearbyIndex,rank:round&&!combination&&span.visual_font_candidates[round-1]?round:0});
            groups.set(span.font_key,group);
          }
        }
        // 某个字体失败后继续收集其他可用样式，最后只增加一次受约束的组合尝试。
        const resourceFailures=[];let resourceError;
        for(const {span,resource,content,choices} of groups.values()){
          try{
            if(!span.emoji&&!span.font_family)throw Error('font_unidentified');
            const info=resource??(span.emoji?await this.resolveEmoji():await this.resolve(span,content,this.config.fontTimeoutMs,true));
            if(span.emoji)for(const {span:part} of choices)Object.assign(part,{font_family:info.family,font_weight:info.weight,font_style:'normal'});
            await packageFont(info,span.font_key);
            for(const choice of choices)if(!resolvedStyles.has(choice.index))resolvedStyles.set(choice.index,{...choice,resource:info,span:structuredClone(choice.span)});
          }catch(error){
            resourceError??=error;resourceFailures.push({family:span.font_family,weight:span.font_weight,
              style:span.font_style,error:error.message,details:error.details??{},trace:error.fontTrace??[]});
            if(!span.emoji&&!nearby&&!combination&&span.font_family){
              try{
                const alternatives=await this.lookupWorker({operation:'alternatives',root:this.config.fontsDir,
                  family:span.font_family,weight:span.font_weight,style:span.font_style,content:requiredContent(content)},this.config);
                const eligible=this.config.systemFonts?alternatives.result.filter(item=>item.resource.editable_embedding!==false):alternatives.result;
                if(eligible.length){
                  const available=nearbyStyles.get(round)??new Map();nearbyStyles.set(round,available);
                  for(const choice of choices)available.set(choice.index,eligible);
                }
              }catch(failure){resourceFailures.push({stage:'nearby_candidates',error:failure.message});}
            }
          }

        }
        if(!nearby&&!combination&&nearbyStyles.has(round))rounds.splice(attempt+1,0,
          ...Array.from({length:Math.max(...[...nearbyStyles.get(round).values()].map(c=>c.length))},(_,nearbyIndex)=>({round,combination:false,nearbyIndex})));
        if(resourceError)throw Object.assign(Error(resourceError.message),{fontTrace:resourceError.fontTrace,
          details:{...resourceError.details,resource_failures:resourceFailures}});
        // 复用 fixes 的局部拆分与来源索引；独立标点、符号及上下标数字可补字，正文仍由主字体覆盖。
        const sourceIndices=[];let sourceIndex=0;
        for(const line of candidate.lines){
          const preserveShaping=line.style_runs.length===1;
          const split=[];
          for(const span of line.style_runs){
            if(span.emoji){split.push(span);sourceIndices.push(sourceIndex++);continue;}
            const symbols=standaloneSymbols(span.text),parts=[];
            let offset=span.start;
            for(const {segment:char} of graphemes.segment(span.text)){
              const length=Array.from(char).length;
              let key=span.font_key,style=span;
              if(!textUnits(char).every(unit=>covers(fonts[key],unit))){
                if(!symbols.has(char))throw Object.assign(Error('missing_glyphs'),{details:{characters:[char],family:span.font_family}});
                const indexed=await this.index();
                const families=fonts[key].monospace?['DejaVu Sans Mono',...symbolFamilies.filter(f=>f!=='DejaVu Sans Mono')]:symbolFamilies;
                const ranks=new Map(families.map((family,index)=>[normalized(family),index]));
                const options=indexed.filter(f=>ranks.has(normalized(f.family))&&covers(f,char));
                options.sort((a,b)=>ranks.get(normalized(a.family))-ranks.get(normalized(b.family))
                  ||Number(a.italic!== (span.font_style==='italic'))-Number(b.italic!== (span.font_style==='italic'))
                  ||Math.abs(a.weight-span.font_weight)-Math.abs(b.weight-span.font_weight)||a.sha256.localeCompare(b.sha256));
                const fallback=options[0];
                if(!fallback)throw Object.assign(Error('missing_symbol_fallback'),{details:{character:char,codepoint:'U+'+char.codePointAt(0).toString(16).toUpperCase().padStart(4,'0'),family:span.font_family}});
                key=JSON.stringify(['symbol',span.font_family,fallback.sha256]);
                await packageFont({...fallback,requested_font_family:span.font_family,
                  font_substitution:{kind:'missing_symbol',requested:span.font_family,actual:fallback.family}},key);
                const weights=fallback.axes.wght;
                style={...span,font_family:fallback.family,font_weight:weights?Math.max(weights[0],Math.min(weights[2],span.font_weight)):fallback.weight,
                  font_style:fallback.italic?'italic':'normal'};
              }
              const prior=parts.at(-1);
              if(prior?.font_key===key){prior.text+=char;prior.end+=length;}
              else parts.push({...style,font_key:key,text:char,start:offset,end:offset+length});
              offset+=length;
            }
            split.push(...parts);sourceIndices.push(...parts.map(()=>sourceIndex));sourceIndex++;
          }
          if(preserveShaping&&split.length>1)line.glyph_fallback_preserve_shaping=true;
          line.style_runs=split;
        }
        const usedKeys=new Set(spans(candidate).map(s=>s.font_key));
        for(const key of Object.keys(fonts))if(!usedKeys.has(key))delete fonts[key];
        const result=await this.withRenderSlot(job,()=>worker({operation:'render',textureDir:job.dir,text:candidate,fonts,width:job.crop.width,height:job.crop.height,output:layoutOnly?null:outputPath,
          window:{x:job.crop.x??0,y:job.crop.y??0,width:job.canvas?.width??job.crop.width,height:job.canvas?.height??job.crop.height}},this.config));
        const rendered=result.result;
        if(original.source_content!=null)rendered.source_content=original.source_content;
        selected={rendered,candidate,fonts,round,combination,nearbyIndex,sourceIndices};
        break;
      } catch(error){lastError=error;attempts.push({round,...(nearby?{nearby_rank:nearbyIndex+1}:{}),error:error.message,details:error.details??{},trace:error.fontTrace??[]});if(/^(emoji_|unsupported_emoji_|empty_emoji_)/.test(error.message))break;}
    }
    if(selected){
        const {rendered,candidate,fonts,round,combination,nearbyIndex,sourceIndices}=selected;
        const bounds=rendered.output_bounds;
        const width=bounds[2]-bounds[0],height=bounds[3]-bounds[1];
        if(layoutOnly){
          const fragments=await this.withRenderSlot(job,()=>worker({operation:'primitives',layout:rendered,fonts},this.config));
          return {layout:rendered,fragments:fragments.result,
            resources:Object.values(fonts).map(info=>({family:info.family,file:info.packaged_file,sha256:info.sha256,
              source:info.source,license:info.license,provenance:path.posix.join(path.posix.dirname(info.packaged_file),'source.json')}))};
        }
        // 多个文字层合成整页时，效果定义 ID 必须全局唯一。
        rendered.page_origin=[(job.crop.x??0)+bounds[0],(job.crop.y??0)+bounds[1]];
        const svg=textSVG(rendered,width,height,'t'+digest(Buffer.from(path.resolve(job.svgPath))).slice(0,12));
        await validateFontReferences(svg,Object.values(fonts).map(info=>({file:info.packaged_file,sha256:info.sha256})),job.dir);
        validateEffectReferences(svg);
        await writeArtifact(job.svgPath,svg);
        if(originalSpans.some(span=>span.pattern_asset?.texture)){
          await this.withRenderSlot(job,()=>new Promise((resolve,reject)=>{
            const child=execFile(this.config.python,[fileURLToPath(new URL('./material-raster.py',import.meta.url))],{timeout:120000},error=>error?reject(error):resolve());
            child.stdin.end(JSON.stringify({svg:job.svgPath,folder:job.dir,output:outputPath,fonts:Object.values(fonts)}));
          }));
        }
        let spanIndex=0;
        const selections=candidate.lines.flatMap((line,lineIndex)=>line.style_runs.map(span=>{
          const origin=sourceIndices[spanIndex],source=originalSpans[origin],rank=combination?resolvedStyles.get(origin).rank:round&&source.visual_font_candidates[round-1]?round:0;
          spanIndex++;
          return {line:lineIndex,start:span.start,end:span.end,original_font_family:source.font_family||null,
            ...(span.emoji?{emoji_substitution:{kind:'fixed_emoji',characters:span.text,requested:source.font_family,actual:fonts[span.font_key].family}}:{}),
            candidate_rank:rank,font_family:fonts[span.font_key].family,font_weight:span.font_weight,font_style:span.font_style,
            ...(fonts[span.font_key].font_substitution?.kind==='missing_symbol'?{symbol_substitution:{...fonts[span.font_key].font_substitution,characters:span.text}}:{}),
            ...(fonts[span.font_key].font_substitution?.kind==='nearby_attributes'?{attribute_substitution:fonts[span.font_key].font_substitution}:{} )};
        }));
        const licenseWarnings=[...new Map(Object.values(fonts).filter(info=>info.license?.status!=='verified')
          .map(info=>[info.sha256,{code:'font_license_unverified',message:fontLicenseWarning(info.license),severity:'warning',
            family:info.family,sha256:info.sha256,cause:info.license?.cause??'license_missing',
            provenance:path.posix.join(path.posix.dirname(info.packaged_file),'source.json')}])).values()];
        const report={sourceText:structuredClone(text),inputCrop:{...job.crop},metadataRecordId:metadataContext().parent_id,licenseStatus:licenseWarnings.length?'unverified':'verified',warnings:licenseWarnings,version:PLANNED_FONT_VERSION,renderer:'explicit_font_file',modelCalls:0,round,selections,inkBounds:rendered.ink_bounds,
          ...(nearbyIndex!==undefined?{nearby_rank:nearbyIndex+1}:{}),
          ...(combination?{candidate_combination:'resolved_styles'}:{}),
          resources:Object.values(fonts).map(info=>({family:info.family,file:info.packaged_file,sha256:info.sha256,requested:info.requested_font_family,
            source:info.source,substitution:info.font_substitution,license:info.license,
            provenance:path.posix.join(path.posix.dirname(info.packaged_file),'source.json')})),
          layout:rendered,attempts,elapsedMs:Math.round(performance.now()-started)};
        if(job.canvas){
          const window=bounds.map((v,i)=>v+(i%2?(job.crop.y??0):(job.crop.x??0)));
          if(textWindowGeometry(job,window))await this.withRenderSlot(job,()=>prepareTextWindow(job,window));
        }
        if(job.canvas){
          const warning=textCanvasOverflow({...job.crop,...job.placement},job.canvas,report.inkBounds);
          job.validationWarnings=(job.validationWarnings??[]).filter(item=>item.code!=='source_canvas_overflow');
          if(warning){job.validationWarnings.push(warning);report.warnings.push(warning);}
        }
        await writeArtifact(path.join(job.dir,'font-render.json'),JSON.stringify(report,null,2)+'\n');
        const {layout,...summary}=report;return {...summary,layoutFile:'font-render.json'};
    }
    await writeArtifact(path.join(job.dir,'font-render.json'),JSON.stringify({metadataRecordId:metadataContext().parent_id,version:PLANNED_FONT_VERSION,modelCalls:0,elapsedMs:Math.round(performance.now()-started),attempts,error:lastError.message,details:lastError.details??{}},null,2)+'\n');
    throw lastError;
  }
}
