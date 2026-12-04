import {authorPatterns} from '../../src/material-fill.mjs';
import {PLAN_VERSION,validateLayerPlan} from './layer-plan.mjs';
import {protocolPath,readablePlanVersion} from './plan-protocol.mjs';
import {recognitionTextMetadata} from '../../src/unified-recognition.mjs';

export function parsePlanningJSON(text) {
  // Accept one fenced object from a model, but never search arbitrary prose for a plausible JSON fragment.
  const cleaned = text.trim().replace(/^```(?:json)?\s*\n([\s\S]*?)\n```$/, '$1');
  try { return JSON.parse(cleaned); }
  catch(e) {
    if(text.includes('stream disconnected before completion'))throw new Error('Codex response stream incomplete'+(text.includes('reason: content_filter')?' (content_filter)':''));
    throw e;
  }
}
export function parsePrediction(text, width, height, {execution=false,authoring=false}={}) {
  const value=parsePlanningJSON(text);
  if(value===null||typeof value!=='object'||Array.isArray(value)||value.coordinate_system!=='original_pixels_xyxy'||!Array.isArray(value.boxes))throw new Error('Invalid prediction envelope');
  if(!readablePlanVersion(value.schema_version) || (authoring && value.schema_version!==PLAN_VERSION))throw new Error('Unsupported planning schema: '+value.schema_version+'; expected '+PLAN_VERSION);
  if(authoring)authorPatterns(value);
  const validated=validateLayerPlan(value.boxes,value.schema_version,{width,height},{authoring});
    const normalize=values=>values.map((n,i)=>n*1000/(i%2?height:width));
    const boxes=validated.boxes.map(b=>({...b,...recognitionTextMetadata(b),x:b.bbox[0],y:b.bbox[1],
      width:b.bbox[2]-b.bbox[0],height:b.bbox[3]-b.bbox[1],bbox_normalized:normalize(b.bbox),
      completion_bbox_normalized:b.reconstruction.completion_bbox===null?null:normalize(b.reconstruction.completion_bbox)}));
    boxes.sort((a,b)=>a.z_index-b.z_index);
    if(!execution){
      // Retain omitted observations; copy only validated coordinate repairs back.
      const publicBoxes=validated.boxes.map((b,i)=>{
        const raw=value.boxes[i];
        const c=structuredClone(Object.fromEntries(['id','kind','label','bbox','z_index','recognition','reconstruction'].map(key=>[key,raw[key]])));c.bbox=b.bbox;
        if(Object.hasOwn(raw.reconstruction,'completion_bbox')||JSON.stringify(b.reconstruction.completion_bbox)!==JSON.stringify(b.bbox))c.reconstruction.completion_bbox=b.reconstruction.completion_bbox;
        if(b.reconstruction.method==='text_svg')c.reconstruction.parameters.lines=b.recognition.text.lines;
        return c;
      }).sort((a,b)=>a.z_index-b.z_index);
      return {schema_version:value.schema_version,coordinate_system:'original_pixels_xyxy',canvas:{width,height},boxes:publicBoxes,
        ...(validated.normalizations.length?{metadata:{planningNormalizations:validated.normalizations.map(n=>({...n,path:protocolPath(n.path)}))}}:{})};
    }
    return {schema_version:value.schema_version,coordinate_system:'original_pixels_xyxy',canvas:{width,height},boxes,
      ...(validated.normalizations.length?{metadata:{planningNormalizations:validated.normalizations}}:{})};
}

// Execution-only representation, shared with saved generation metadata.
export const parseExecutionPrediction=(text,width,height)=>parsePrediction(text,width,height,{execution:true});
