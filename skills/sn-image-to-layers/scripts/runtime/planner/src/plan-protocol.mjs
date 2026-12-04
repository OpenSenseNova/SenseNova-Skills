// Public planning format. Execution keeps its existing layout behind this adapter.
export const PLAN_VERSION='layer-plan-v15';
export const readablePlanVersion=version=>version===PLAN_VERSION||version==='layer-plan-v14';
const object=v=>v!==null&&typeof v==='object'&&!Array.isArray(v);
const own=(v,k)=>Object.hasOwn(v,k);
const observations=['clipped_edges','occluded_by','includes','excludes','uncertainties'];
const visible=['visible_anchors','visible_contours','visible_lines'];
const completion=['hidden_parts','completion_strategy'];
const textParameters=['content','lines','index_unit'];
const payloadFor=method=>({geometry_svg:'geometry',background_script:'background',direct_extract:'extraction'}[method]);
function move(from,to,keys){for(const key of keys)if(own(from,key)){to[key]=from[key];delete from[key];}}

/** Serialize execution metadata into the public planning layout. */
export function planningLayer(layer){
  if(!object(layer))return structuredClone(layer);
  const result=structuredClone(layer),p=result.reconstruction,r=result.recognition;
  if(!object(p)||!object(r))return result;
  move(p,r,observations);
  if(r.completion){
    move(r.completion,r,visible);move(r.completion,p,completion);
    // Completion status is derived during execution, not supplied by planning.
    if(r.completion.status!==undefined&&r.completion.status!=='ready')throw Error('Invalid completion status');
    delete r.completion.status;
    if(Object.keys(r.completion).length)throw Error('Unknown completion fields');
    delete r.completion;
  }
  if(r.completion===null)delete r.completion;
  const payload=payloadFor(p.method);
  if(payload&&own(r,payload)){p.parameters=r[payload];delete r[payload];}
  if(r.text){
    const parameters={};move(r.text,parameters,textParameters);
    if(Object.keys(parameters).length)p.parameters=parameters;
  }
  return result;
}

export function protocolPath(message){
  return message
    .replace(/reconstruction\.(clipped_edges|occluded_by|includes|excludes|uncertainties)/g,'recognition.$1')
    .replace(/reconstruction\.(visible_anchors|visible_contours|visible_lines)/g,'recognition.$1')
    .replace(/recognition\.completion\.(visible_anchors|visible_contours|visible_lines)/g,'recognition.$1')
    .replace(/recognition\.completion\.(hidden_parts|completion_strategy)/g,'reconstruction.$1')
    .replace(/recognition\.(geometry|background|extraction)/g,'reconstruction.parameters')
    .replace(/recognition\.text\.(content|lines|index_unit)/g,'reconstruction.parameters.$1')
    .replace(/recognition\.completion/g,'recognition / reconstruction completion fields');
}

/** Decode the current planning protocol into execution metadata. */
export function executionLayers(boxes,version,{issues}={}){
  if(!readablePlanVersion(version))throw Error('Unsupported planning schema: '+version+'; expected '+PLAN_VERSION);
  if(!Array.isArray(boxes))throw Error('Invalid planning boxes');
  const errors=[];
  const fields=(value,allowed,location)=>{
    if(!object(value)){errors.push(`${location}: expected an object`);return false;}
    for(const key of Object.keys(value))if(!allowed.includes(key)){
      const here=`${location}.${key}`,destination=protocolPath(here);
      errors.push(`${here}: unsupported ${version.replace('layer-plan-','')} field${destination!==here?`; use ${destination}`:''}`);
    }
    return true;
  };
  const decoded=Array.from(boxes,(layer,index)=>{
    const location=`boxes[${index}] (id=${layer?.id??'missing'})`;
    if(!object(layer)){errors.push(`${location}: expected a layer object`);return layer;}
    const p=layer.reconstruction,r=layer.recognition;
    const pOK=fields(p,['method','evidence','completion_bbox','parameters',...completion],`${location}.reconstruction`);
    const rOK=fields(r,['visibility','has_unplanned_occluders','surface','text',...observations,...visible],`${location}.recognition`);
    if(!pOK||!rOK)return layer;
    if(r.text!==undefined)fields(r.text,['transcription_kind','inference_basis','visible_fragments','visible_content_complete','inferred_ranges'],`${location}.recognition.text`);
    if(p.parameters!==undefined)fields(p.parameters,
      p.method==='text_svg'?['lines','content','index_unit']:
      p.method==='geometry_svg'?['primitives','clip_to_viewport']:
      p.method==='background_script'?(version===PLAN_VERSION && p.parameters?.type==='layered'?['type','base_color','layers']:['type','color','start','end','stops']):
      p.method==='direct_extract'?['operation','contour','output_bbox']:
      p.method==='generate'&&layer.kind==='text'?['content','index_unit']:[],`${location}.reconstruction.parameters`);
    const result=structuredClone(layer),rp=result.reconstruction,rr=result.recognition;
    move(rr,rp,observations);
    const c={};move(rr,c,visible);move(rp,c,completion);
    if(Object.keys(c).length)rr.completion=c;
    const parameters=rp.parameters;delete rp.parameters;
    const payload=payloadFor(rp.method);
    if(payload&&parameters!==undefined)rr[payload]=parameters;
    if(layer.kind==='text'&&object(parameters))rr.text={...rr.text,...parameters};
    return result;
  });
  // Structural issues must not silently discard or overwrite data.
  if(issues)issues.push(...errors.map(m=>new Error(m)));
  else if(errors.length)throw new AggregateError(errors.map(m=>new Error(m)),`Planning validation failed (${errors.length} issues):\n${errors.map((m,i)=>`${i+1}. ${m}`).join('\n')}`);
  return decoded;
}

// JSON member order is not part of the planning protocol or reuse identity.
export function semanticJSON(value){
  return JSON.stringify(value,(_key,item)=>object(item)?Object.fromEntries(Object.keys(item).sort().map(key=>[key,item[key]])):item);
}
