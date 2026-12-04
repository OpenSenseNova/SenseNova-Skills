import {resolveAuthoredTextRanges} from '../../src/text-selection.mjs';
import {validateUnifiedRecognitionPlan} from '../../src/unified-recognition.mjs';
import {PLAN_VERSION,readablePlanVersion,executionLayers,protocolPath} from './plan-protocol.mjs';
export {PLAN_VERSION} from './plan-protocol.mjs';
export const hasUnifiedRecognition=readablePlanVersion;
export const hasModelZIndex=hasUnifiedRecognition;
export const hasReconstruction=hasUnifiedRecognition;
export const pipelinesForVersion=()=>['svg_reconstruction','geometry_reconstruction','background_reconstruction','direct_extraction','segmentation'];
export const getPipeline=box=>box?.next_step;

export function validateLayerPlan(boxes,version=PLAN_VERSION,canvas=null,{authoring=false}={}){
  const issues=[],input=executionLayers(boxes,version,{issues});
  if(authoring)for(const [i,layer] of input.entries()){
    if(layer?.kind==='text'&&layer.reconstruction?.method==='text_svg')
      issues.push(...resolveAuthoredTextRanges(layer.recognition?.text?.lines,`boxes[${i}] (id=${layer.id}).reconstruction.parameters.lines`));
  }
  let validated;
  try{validated=validateUnifiedRecognitionPlan(input,canvas);}
  catch(error){issues.push(...(error.errors??[error]).map(e=>Object.assign(new Error(protocolPath(e.message),{cause:e}),
    {diagnostics:e.diagnostics?.map(d=>({...d,field:protocolPath(d.field)}))})));}
  if(issues.length){
    const errors=[...new Map(issues.map(e=>[e.message,e])).values()];
    throw Object.assign(new AggregateError(errors,`Planning validation failed (${errors.length} issues):\n${errors.map((e,i)=>`${i+1}. ${e.message}`).join('\n')}`),
      {diagnostics:errors.flatMap(e=>e.diagnostics??[])});
  }
  return validated;
}
