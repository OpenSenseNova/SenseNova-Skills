import {validateExtractionSpec} from './contour-extraction.mjs';
import {validateGeometryViewport,geometryPlanningBounds} from './geometry-spec.mjs';
import {validateReconstructionBrief,applyFallbackContours} from './reconstruction-brief.mjs';
import {validateTextTranscription} from './text-transcription.mjs';
import {plannedMethod,METHOD_PIPELINES} from './planned-method.mjs';
import {validateBackgroundSpec} from './background-script.mjs';
import {TEXT_FIELDS,validatePlannedTextLayout} from './planned-text-contract.mjs';

export const UNIFIED_RECOGNITION_VERSION = 3;
const object = value => value !== null && typeof value === 'object' && !Array.isArray(value);
const nonempty = value => typeof value === 'string' && value.trim().length > 0;
const finite = value => typeof value === 'number' && Number.isFinite(value);
const compact = value => value.replace(/\s+/gu, '');
const contains = (outer, inner) => outer[0] <= inner[0] && outer[1] <= inner[1] && outer[2] >= inner[2] && outer[3] >= inner[3];
const box = value => Array.isArray(value) && value.length === 4 && value.every(Number.isSafeInteger) && value[2] > value[0] && value[3] > value[1];
const strings = (value, unique = true) => Array.isArray(value) && value.every(nonempty) && (!unique || new Set(value).size === value.length);

/** Geometry positions are absolute source pixels; lengths and angles never move. */
export function translateGeometry(geometry, dx, dy) {
  const result = structuredClone(geometry);
  const point = p => [p[0] + dx, p[1] + dy];
  for (const p of result.primitives ?? []) {
    for (const key of ['x', 'x1', 'x2', 'cx']) if (p[key] !== undefined) p[key] += dx;
    for (const key of ['y', 'y1', 'y2', 'cy']) if (p[key] !== undefined) p[key] += dy;
    for (const key of ['start', 'control', 'control1', 'control2', 'end']) if (p[key]) p[key] = point(p[key]);
    if (p.points) p.points = p.points.map(point);
    if (p.rotation) { p.rotation.cx += dx; p.rotation.cy += dy; }
  }
  return result;
}

// Grow to the complete text range while preserving coordinates and canvas bounds.
function expandTextBox(outer,inner,canvas) {
  if(!box(outer)||!box(inner)||!canvas)return outer;
  const expanded=[Math.min(outer[0],inner[0]),Math.min(outer[1],inner[1]),Math.max(outer[2],inner[2]),Math.max(outer[3],inner[3])];
  return contains([0,0,canvas.width,canvas.height],outer)&&contains([0,0,canvas.width,canvas.height],expanded)?expanded:outer;
}

function recordNormalization(target,key,value,path,reason,normalizations) {
  if(JSON.stringify(target[key])===JSON.stringify(value))return;
  normalizations.push({path,reason,...(Object.hasOwn(target,key)?{before:target[key]}:{}),after:value});
  target[key]=value;
}

function normalizeTextLine(line, canvas, location, normalizations) {
  const result={...line};
  const record=(key,value,reason)=>recordNormalization(result,key,value,`${location}.${key}`,reason,normalizations);
  record('bbox',expandTextBox(result.bbox,result.ink_bbox,canvas),'text_boundary_expansion');
  return result;
}

function addPlanningIssue(issues,location,error) {
  for(const issue of error.errors??[error])issues.push(Object.assign(
    Error(issue.message.includes(location)?issue.message:`${location}${issue.message.startsWith('lines[')?'.':': '}${issue.message}`,{cause:issue}),
    {diagnostics:issue.diagnostics?.map(d=>({...d,field:`${location}.${d.field}`}))}));
}
function throwPlanningIssues(issues) {
  if(!issues.length)return;
  const errors=[...new Map(issues.map(issue=>{const e=typeof issue==='string'?Error(issue):issue;return [e.message,e];})).values()];
  throw Object.assign(new AggregateError(errors,
    `Planning validation failed (${errors.length} issues):\n${errors.map((e,index)=>`${index+1}. ${e.message}`).join('\n')}`),
    {diagnostics:errors.flatMap(e=>e.diagnostics??[])});
}

/** Defaults and derived text are runtime values, not repeated model judgments. */
function normalizeRecognitionLayer(layer,index,normalizations,issues,canvas,geometryChecks=new Map()) {
    const location=`boxes[${index}] (id=${layer?.id??'missing'})`;
    if(!object(layer)) throw Error(`${location}: expected a layer object`);
    for(const key of ['reconstruction','recognition']) if(!object(layer[key])) throw Error(`${location}.${key}: expected an object`);
    const p=layer.reconstruction??{},r=layer.recognition??{};
    const reconstruction={completion_bbox:layer.bbox,clipped_edges:[],occluded_by:[],includes:[],excludes:[],uncertainties:[],...p};
    const recognition={...(layer.kind==='background'?{visibility:'clear'}:{}),...r};
    if (r.completion) {
      if(!object(r.completion))throw Error(`${location}.recognition.completion: expected an object`);
      if(r.completion.status!==undefined&&r.completion.status!=='ready')issues.push(`${location}.recognition.completion: Completion status is derived; provide executable completion evidence`);
      recognition.completion={...r.completion,status:'ready'};
    }
    if (r.text) {
      if(!object(r.text))throw Error(`${location}.recognition.text: expected an object`);
      if(r.text.lines!==undefined&&(!Array.isArray(r.text.lines)||r.text.lines.some(line=>!object(line)))) issues.push(`${location}.recognition.text.lines: expected an array of text line objects`);
      const content=p.method==='text_svg' ? (Array.isArray(r.text.lines)?r.text.lines.map(line=>line?.text).join('\n'):undefined) : r.text.content;
      if(p.method==='text_svg'&&r.text.content!==undefined&&r.text.content!==content)issues.push(`${location}.recognition.text: Text content differs from lines`);
      recognition.text={...r.text,content,visible_fragments:(Array.isArray(r.completion?.visible_lines)?r.completion.visible_lines.flatMap(line=>line?.fragments??[]):undefined)
        ?? (r.text.transcription_kind==='observed'&&nonempty(content)?[content]:[])};
      if(p.method==='text_svg'&&Array.isArray(r.text.lines)) recognition.text.lines=r.text.lines.map((line,lineIndex)=>
        object(line)?normalizeTextLine(line,canvas,`${location}.recognition.text.lines[${lineIndex}]`,normalizations):line);
    }
    const result={...layer,reconstruction,recognition};
    if(layer.kind==='object'&&p.method==='geometry_svg'&&object(r.geometry)&&canvas&&box(layer.bbox)&&box(reconstruction.completion_bbox)
      &&contains([0,0,canvas.width,canvas.height],reconstruction.completion_bbox)&&contains(reconstruction.completion_bbox,layer.bbox)) {
      try {
        fields(r.geometry,['primitives','clip_to_viewport'],'geometry',`${location}.recognition.geometry`);
        const geometryBounds=geometryPlanningBounds(r.geometry,canvas),original=reconstruction.completion_bbox;
        geometryChecks.set(result,true);
        const expanded=[Math.min(original[0],geometryBounds[0]),Math.min(original[1],geometryBounds[1]),Math.max(original[2],geometryBounds[2]),Math.max(original[3],geometryBounds[3])];
        // A reconstructed shape does not turn hidden portions into observations.
        if(r.visibility==='clear')recordNormalization(result,'bbox',
          [Math.min(layer.bbox[0],geometryBounds[0]),Math.min(layer.bbox[1],geometryBounds[1]),Math.max(layer.bbox[2],geometryBounds[2]),Math.max(layer.bbox[3],geometryBounds[3])],
          `${location}.bbox`,'geometry_boundary_expansion',normalizations);
        recordNormalization(reconstruction,'completion_bbox',expanded,`${location}.reconstruction.completion_bbox`,'geometry_boundary_expansion',normalizations);
      } catch(error){geometryChecks.set(result,false);addPlanningIssue(issues,`${location}.recognition.geometry`,error);}
    }
    if(layer.kind==='text'&&p.method==='text_svg'&&box(layer.bbox)&&box(reconstruction.completion_bbox)
      &&contains(reconstruction.completion_bbox,layer.bbox)&&Array.isArray(recognition.text?.lines)) {
      const original=reconstruction.completion_bbox;
      let required=[...original];
      for(const line of recognition.text.lines) {
        if(!object(line))continue;
        if(box(line.bbox))required=[Math.min(required[0],line.bbox[0]),Math.min(required[1],line.bbox[1]),Math.max(required[2],line.bbox[2]),Math.max(required[3],line.bbox[3])];
        if(finite(line.baseline_y)){required[1]=Math.min(required[1],Math.floor(line.baseline_y));required[3]=Math.max(required[3],Math.ceil(line.baseline_y));}
      }
      const expanded=expandTextBox(original,required,canvas);
      if(JSON.stringify(original)===JSON.stringify(layer.bbox))
        recordNormalization(result,'bbox',expanded,`${location}.bbox`,'text_boundary_expansion',normalizations);
      recordNormalization(reconstruction,'completion_bbox',expanded,`${location}.reconstruction.completion_bbox`,'text_boundary_expansion',normalizations);
    }
    return result;
}

export function normalizeRecognitionPlan(boxes,canvas) {
  const issues=[];
  const normalized=Array.from(boxes,(layer,index)=>{
    try{return normalizeRecognitionLayer(layer,index,[],issues,canvas);}
    catch(error){issues.push(`boxes[${index}] (id=${layer?.id??'missing'}): ${error.message}`);return null;}
  });
  throwPlanningIssues(issues);
  return normalized;
}

export function recognitionTextMetadata(layer) {
  const next_step=METHOD_PIPELINES[plannedMethod(layer)];
  if (layer.kind!=='text') return {text:null,text_legibility:'not_text',next_step};
  const text=layer.recognition.text;
  if (text.transcription_kind==='observed'&&nonempty(text.content)) return {text:text.content,text_legibility:'clear',next_step};
  const visible=text.visible_fragments??[];
  return {text:visible.length?visible.join('[不清晰]'):null,text_legibility:visible.length?'partial':'unreadable',next_step};
}

export function isUnifiedAssessment(assessment,job) {
  return assessment?.recognition_source==='unified'&&assessment.recognition_version===UNIFIED_RECOGNITION_VERSION&&object(job?.meta?.recognition);
}

export function assessmentForJob(job) {
  const layer=job.meta,r=layer?.recognition,p=layer?.reconstruction;
  plannedMethod(layer);
  if (!object(r)) throw Error('Missing planning recognition');
  const {x,y,width,height}=job.crop,xyxy=values=>values.map((n,i)=>n-(i%2?y:x));
  const assessment={recognition_source:'unified',recognition_version:UNIFIED_RECOGNITION_VERSION,
    visibility:r.visibility,actual_occluder_ids:[...(p.occluded_by??[])],evidence:p.evidence,
    ...(r.has_unplanned_occluders!==undefined?{has_unplanned_occluders:r.has_unplanned_occluders}:{})};
  if (r.text) assessment.text={...structuredClone(r.text),...(r.text.lines?{lines:r.text.lines.map(line=>{
    if(!object(line))return line;
    const local=box=>Array.isArray(box)&&box.length===4&&box.every(Number.isFinite)
      ?[box[0]-x,box[1]-y,box[2]-box[0],box[3]-box[1]]:box;
    return {...line,bbox:local(line.bbox),
      ...(line.line_layouts?{line_layouts:line.line_layouts.map(r=>({...r,x:r.x-x,baseline_y:r.baseline_y-y}))}:{}),
      ...(line.ink_bbox?{ink_bbox:local(line.ink_bbox)}:{}),
      ...(line.baseline_y!=null?{baseline_y:Number.isFinite(line.baseline_y)?line.baseline_y-y:line.baseline_y}:{})};
  })}:{})};
  if (r.geometry) assessment.geometry=translateGeometry(r.geometry,-x,-y);
  if (r.completion) {
    const c=r.completion,bounds=p.completion_bbox??layer.bbox;
    assessment.reconstruction_brief={status:contains([x,y,x+width,y+height],bounds)?'ready':'revise_bounds',
      visible_anchors:[...c.visible_anchors],hidden_parts:[...c.hidden_parts],completion_strategy:c.completion_strategy,
      uncertainties:[...(p.uncertainties??[])],completion_bbox_crop:xyxy(bounds),source_clip_edges:[...(p.clipped_edges??[])],
      ...(c.visible_contours?{visible_contours_crop:c.visible_contours.map(segment=>({...segment,points:segment.points.map(([px,py])=>[px-x,py-y])}))}:{}),
      ...(c.visible_lines?{visible_lines_crop:c.visible_lines.map(line=>({...line,bbox:xyxy(line.bbox)}))}:{}),
      ...(layer.kind==='text'&&r.visibility!=='clear'?{text_completion:{policy:'infer_hidden_preserve_visible',
        visible_fragments:[...(r.text.visible_fragments??[])],inferred_content:r.text.transcription_kind==='inferred'?r.text.content:null,
        inference_basis:r.text.inference_basis??c.completion_strategy,certainty:'approximate'}}:{})};
  }
  return assessment;
}

export function reuseReconstructionBrief(result,job) {
  let brief=job.reconstructionBrief;
  if(result.reconstructionBrief){
    if(job.meta.reconstruction.method==='text_svg'){
      // 渲染在 prediction 落盘前失败时，从同一份规划重建说明，仍核对保存值。
      const assessment=result.status==='error'&&result.prediction==null
        ?assessmentForJob(job):result.prediction?.assessment;
      brief=structuredClone(assessment?.reconstruction_brief??null);
    }else brief=validateReconstructionBrief(applyFallbackContours(
      result.prediction?.assessment??{reconstruction_brief:result.reconstructionBrief},job,result.graphicFallback?.observation),
      job,{required:true,requireContours:Boolean(result.workingWindow)});
  }
  if(JSON.stringify(result.reconstructionBrief??null)!==JSON.stringify(brief??null))throw Error('Reuse reconstruction brief mismatch');
  return brief;
}

function fields(value,allowed,label,location) {
  if (!object(value)) throw Error(`Invalid ${label} fields at ${location}: expected an object`);
  const unexpected=Object.keys(value).filter(key=>!allowed.includes(key));
  if (!unexpected.length) return;
  const destinations={method:'reconstruction.method',completion_bbox:'reconstruction.completion_bbox',
    clipped_edges:'reconstruction.clipped_edges',occluded_by:'reconstruction.occluded_by',
    includes:'reconstruction.includes',excludes:'reconstruction.excludes',evidence:'reconstruction.evidence',uncertainties:'reconstruction.uncertainties',
    visibility:'recognition.visibility',has_unplanned_occluders:'recognition.has_unplanned_occluders',
    visible_contours:'recognition.completion.visible_contours',visible_lines:'recognition.completion.visible_lines'};
  const details=unexpected.map(key=>`${location}.${key}${destinations[key]?` belongs at ${destinations[key]}`:' is not allowed; remove it'}`);
  throw Error(`Invalid ${label} fields: ${details.join('; ')}. Allowed keys at ${location}: ${allowed.join(', ')}`);
}
export function validateUnifiedRecognitionPlan(input,canvas) {
  if (!canvas||![canvas.width,canvas.height].every(n=>Number.isSafeInteger(n)&&n>0)) throw Error('Planning requires source canvas dimensions');
  if (!Array.isArray(input)||!input.length) throw Error('Invalid planning boxes');
  const geometryChecks=new Map();
  const issues=[],normalizations=[],canvasBox=[0,0,canvas.width,canvas.height],ids=new Set(),zs=new Set();
  // Independent checks continue; dependent checks run only with valid prerequisites.
  const check=(location,fn)=>{
    try {fn();return true;}
    catch(error){addPlanningIssue(issues,location,error);return false;}
  };
  const boxes=Array.from(input,(layer,index)=>{
    let normalized=null;
    check(`boxes[${index}] (id=${layer?.id??'missing'})`,()=>{normalized=normalizeRecognitionLayer(layer,index,normalizations,issues,canvas,geometryChecks);});
    return normalized;
  });
  for (const [index,layer] of boxes.entries()) {
    if(!layer)continue;
    const location=`boxes[${index}] (id=${layer.id})`;
    const {id,kind,bbox,z_index:z,reconstruction:p,recognition:r}=layer;
    let method;
    check(`${location}.reconstruction.method`,()=>{method=plannedMethod(layer);});
    check(`${location}.id`,()=>{if(!/^b\d{3,}$/.test(id)||ids.has(id))throw Error('Invalid layer identity/order');});
    check(`${location}.z_index`,()=>{if(!Number.isSafeInteger(z)||z<0||zs.has(z))throw Error('Invalid layer identity/order');});
    ids.add(id);zs.add(z);
    check(`${location}.label`,()=>{if(!nonempty(layer.label))throw Error('Invalid subject label');});
    const bboxValid=check(`${location}.bbox`,()=>{if(!box(bbox)||!contains(canvasBox,bbox))throw Error('Invalid subject/bbox: '+id);});
    check(`${location}.reconstruction`,()=>fields(p,['method','completion_bbox','clipped_edges','occluded_by','includes','excludes','evidence','uncertainties'],'reconstruction',`${location}.reconstruction`));
    check(`${location}.reconstruction.evidence`,()=>{if(!nonempty(p.evidence))throw Error('Invalid evidence: '+id);});
    const boundsValid=check(`${location}.reconstruction.completion_bbox`,()=>{
      if(!box(p.completion_bbox)||!contains(canvasBox,p.completion_bbox)||(bboxValid&&!contains(p.completion_bbox,bbox)))throw Error('Invalid completion_bbox: '+id);
    });
    for (const key of ['clipped_edges','occluded_by','includes','excludes','uncertainties'])
      check(`${location}.reconstruction.${key}`,()=>{if(!strings(p[key]))throw Error('Invalid '+key+': '+id);});
    if(strings(p.includes)&&strings(p.excludes))check(`${location}.reconstruction.excludes`,()=>{
      const retained=new Set(p.includes.map(value=>value.trim()));
      if(p.excludes.some(value=>retained.has(value.trim())))throw Error('Same content appears in both includes and excludes: '+id);
    });
    if(strings(p.clipped_edges)&&bboxValid) for(const edge of p.clipped_edges) check(`${location}.reconstruction.clipped_edges`,()=>{
      const i=['left','top','right','bottom'].indexOf(edge);if(i<0||bbox[i]!==canvasBox[i])throw Error('Invalid clipped edge: '+id);
    });
    check(`${location}.recognition`,()=>fields(r,['visibility','has_unplanned_occluders','text','geometry','background','extraction','surface','completion'],'recognition',`${location}.recognition`));
    check(`${location}.recognition.visibility`,()=>{if(!['clear','occluded','uncertain'].includes(r.visibility))throw Error('Invalid visibility: '+id);});
    check(`${location}.recognition.has_unplanned_occluders`,()=>{
      if(r.visibility==='occluded'&&typeof r.has_unplanned_occluders!=='boolean')throw Error('Missing unplanned occlusion flag: '+id);
      if(r.has_unplanned_occluders!==undefined&&typeof r.has_unplanned_occluders!=='boolean')throw Error('Invalid unplanned occlusion flag: '+id);
    });
    if(strings(p.occluded_by)) check(`${location}.recognition.visibility`,()=>{
      if(r.visibility==='clear'&&(p.occluded_by.length||r.has_unplanned_occluders===true))throw Error('Clear target has occluders: '+id);
    });
    const payload={text_svg:'text',geometry_svg:'geometry',background_script:'background',direct_extract:'extraction'}[method];
    if(method) for(const key of ['text','geometry','background','extraction']) check(`${location}.recognition.${key}`,()=>{
      const expected=key===payload||(key==='text'&&kind==='text');
      if(expected!==Object.hasOwn(r,key)||(expected&&!object(r[key])))throw Error('Method-specific '+key+' parameters missing or unrelated: '+id);
    });
    if(kind==='background') check(location,()=>{
      if(z!==0||JSON.stringify(bbox)!==JSON.stringify(canvasBox)||JSON.stringify(p.completion_bbox)!==JSON.stringify(canvasBox)
        ||r.visibility!=='clear'||!strings(p.occluded_by)||p.occluded_by.length||!strings(p.clipped_edges)||p.clipped_edges.length||r.completion||r.surface)throw Error('Invalid full-canvas background');
    });
    else check(`${location}.z_index`,()=>{if(z===0)throw Error('Foreground z_index must be positive');});
    if(r.background)check(`${location}.recognition.background`,()=>validateBackgroundSpec(r.background,canvas));
    if(r.surface!==undefined) {
      check(`${location}.recognition.surface`,()=>fields(r.surface,['type','evidence'],'surface',`${location}.recognition.surface`));
      if(object(r.surface))check(`${location}.recognition.surface`,()=>{
        if(r.surface.type!=='complete_rectangular_plane'||!nonempty(r.surface.evidence)||kind!=='object'||r.visibility!=='clear'
          ||!strings(p.occluded_by)||p.occluded_by.length||r.has_unplanned_occluders===true||!strings(p.clipped_edges)||p.clipped_edges.length||r.completion
          ||JSON.stringify(p.completion_bbox)!==JSON.stringify(bbox))throw Error('Invalid complete rectangular surface observation: '+id);
      });
    }
    if(r.extraction) {
      check(`${location}.recognition.extraction`,()=>validateExtractionSpec(r.extraction));
      if(object(r.extraction))check(`${location}.recognition.extraction`,()=>{
        if(!['simple_matting','rectangular_crop','contour_clip'].includes(r.extraction.operation)||r.visibility!=='clear'||!strings(p.occluded_by)||p.occluded_by.length
          ||r.has_unplanned_occluders===true||r.completion||JSON.stringify(p.completion_bbox)!==JSON.stringify(bbox))throw Error('Invalid direct extraction conditions: '+id);
        if(r.extraction.output_bbox&&!contains(canvasBox,r.extraction.output_bbox))throw Error('Extraction output_bbox must remain inside canvas');
        if(r.extraction.operation==='rectangular_crop'&&!r.surface)throw Error('Rectangular extraction requires surface evidence');
      });
    }
    const bounds=p.completion_bbox;
    const job=boundsValid?{meta:layer,canvas,crop:{x:bounds[0],y:bounds[1],width:bounds[2]-bounds[0],height:bounds[3]-bounds[1]}}:null;
    let geometryReady=!r.geometry;
    if(r.geometry) {
      const geometryLocation=`${location}.recognition.geometry`;
      geometryReady=geometryChecks.get(layer)??check(geometryLocation,()=>{
        fields(r.geometry,['primitives','clip_to_viewport'],'geometry',geometryLocation);
        geometryPlanningBounds(r.geometry,canvas);
      });
      if(geometryReady&&job)geometryReady=check(geometryLocation,()=>validateGeometryViewport(translateGeometry(r.geometry,-bounds[0],-bounds[1]),job.crop));
    }
    let textReady=false;
    if(r.text) {
      const t=r.text;
      check(`${location}.recognition.text`,()=>fields(t,TEXT_FIELDS,'text',`${location}.recognition.text`));
      check(`${location}.recognition.text.transcription_kind`,()=>{
        if(!['observed','inferred'].includes(t.transcription_kind))throw Error('Invalid transcription_kind: '+id+'; expected observed or inferred');
      });
      check(`${location}.recognition.text.visible_fragments`,()=>{
        if(!strings(t.visible_fragments,false))throw Error('Invalid visible_fragments: '+id);
      });
      check(`${location}.recognition.text.content`,()=>{
        if(t.content!==null&&!nonempty(t.content))throw Error('Invalid text content: '+id);
      });
      if(method==='text_svg') {
        const linesValid=check(`${location}.recognition.text.lines`,()=>{
          if(!Array.isArray(t.lines)||!t.lines.length)throw Error('text_svg requires complete lines');
        });
        textReady=linesValid;
      } else if(method)check(`${location}.recognition.text.lines`,()=>{if(t.lines!==undefined)throw Error('Generated text must not include font rendering lines');});
    }
    check(`${location}.recognition.completion`,()=>{if(r.visibility!=='clear'&&!r.completion)throw Error('Missing completion observations: '+id);});
    let completionReady=!r.completion;
    if(r.completion) {
      const c=r.completion;
      check(`${location}.recognition.completion`,()=>fields(c,['status','visible_anchors','hidden_parts','completion_strategy','visible_contours','visible_lines'],'completion',`${location}.recognition.completion`));
      completionReady=check(`${location}.recognition.completion`,()=>{
        if(r.visibility==='clear'||kind==='background')throw Error('Clear layers do not need completion');
        if(!strings(c.visible_anchors)||!strings(c.hidden_parts)||!nonempty(c.completion_strategy))throw Error('Invalid completion evidence');
        if(c.visible_contours!==undefined&&(!Array.isArray(c.visible_contours)||c.visible_contours.some(segment=>!object(segment)||!Array.isArray(segment.points)||segment.points.some(point=>!Array.isArray(point)))))throw Error('Invalid visible_contours');
        if(c.visible_lines!==undefined&&(!Array.isArray(c.visible_lines)||c.visible_lines.some(line=>!object(line)||!Array.isArray(line.bbox))))throw Error('Invalid visible_lines');
      });
    }
    let assessment;
    if(job&&bboxValid&&method&&completionReady&&strings(p.occluded_by)&&strings(p.clipped_edges)&&strings(p.uncertainties)
      &&(!r.text||method!=='text_svg'||textReady)) check(location,()=>{
      job.meta={...layer,...(kind==='text'&&object(r.text)?recognitionTextMetadata(layer):{}),
        ...(!geometryReady?{recognition:{...r,geometry:undefined}}:{})};
      assessment=assessmentForJob(job);
    });
    if(assessment&&r.completion)check(`${location}.recognition.completion`,()=>validateReconstructionBrief(assessment,job,{required:true,requireContours:kind==='object'&&method==='generate'}));
    if(assessment&&kind==='text'&&method==='text_svg') {
      check(`${location}.recognition.text`,()=>validateTextTranscription(assessment.text,assessment,job));
      // One pass validates every line and cross-line invariants, collecting
      // independent line errors without re-running the entire text per line.
      check(`${location}.recognition.text`,()=>validatePlannedTextLayout(assessment.text));
    }
    if(kind==='text'&&method==='generate'&&nonempty(r.text?.content)&&strings(r.text.visible_fragments,false))check(`${location}.recognition.text.content`,()=>{
      let cursor=0;const content=compact(r.text.content);
      for(const fragment of r.text.visible_fragments){const at=content.indexOf(compact(fragment),cursor);if(at<0)throw Error('Text candidate must preserve visible fragments');cursor=at+compact(fragment).length;}
    });
  }
  check('boxes',()=>{if(boxes.filter(b=>b?.kind==='background').length!==1)throw Error('Exactly one full-canvas background is required');});
  // Keep independently valid references reviewable even when another layer failed normalization.
  const byId=new Map(input.filter(object).map(b=>[b.id,b]));
  for(const layer of boxes)if(layer)byId.set(layer.id,layer);
  for(const [index,layer] of boxes.entries()) if(layer&&strings(layer.reconstruction.occluded_by))for(const id of layer.reconstruction.occluded_by) {
    const location=`boxes[${index}] (id=${layer.id}).reconstruction.occluded_by`;
    check(location,()=>{
      const other=byId.get(id);
      if(!other||other.kind==='background'||!Number.isSafeInteger(other.z_index)||other.z_index<=layer.z_index)throw Error('Invalid higher-z occluder reference: '+id);
      const a=layer.reconstruction.completion_bbox,b=other.reconstruction?.completion_bbox??other.bbox;
      if(box(a)&&box(b)&&(Math.min(a[2],b[2])<=Math.max(a[0],b[0])||Math.min(a[3],b[3])<=Math.max(a[1],b[1])))throw Error('Occluder does not intersect target: '+id);
    });
  }
  throwPlanningIssues(issues);
  return {boxes,normalizations};
}
