import {prepareTextRenderInput} from './text-render-input.mjs';
import {TEXT_LINE_EFFECTS,TEXT_RUN_EFFECTS} from './text-effects.mjs';

export const TEXT_LINE_FIELDS=['content_id','selection_styles','content_type','math_style','text','font_family','font_size_px','font_weight','font_style','color','bbox','ink_bbox',
  'baseline_path','line_height_px','line_layouts','skew_convention','baseline_y','paragraph_id','align','rotation_deg','skew_x_deg','writing_mode','text_orientation','letter_spacing_px','visual_font_candidates','style_runs',
  ...TEXT_LINE_EFFECTS];
export const TEXT_RUN_FIELDS=['start','end','text','font_family','font_size_px','font_weight','font_style','color','letter_spacing_px',
  'baseline_shift_px','vertical_align','visual_font_candidates',...TEXT_RUN_EFFECTS];
export const TEXT_FIELDS=['content','lines','transcription_kind','inference_basis','visible_fragments','visible_content_complete','index_unit','inferred_ranges'];

// External field ownership is checked here; all executable values use the same
// contract as the renderer. Completeness/inference annotations are not proof of
// visual correctness and do not gate an otherwise renderable candidate.
export function validatePlannedTextLayout(text,{legacyStyle=false}={}) {
  const errors=[];
  for(const [i,line] of (Array.isArray(text?.lines)?text.lines:[]).entries()) {
    if(!line||typeof line!=='object')continue;
    const check=(value,allowed,label)=>{
      if(!value||typeof value!=='object'||Array.isArray(value))return;
      const unknown=Object.keys(value).filter(key=>!allowed.includes(key));
      for(const key of unknown)errors.push(Error(`lines[${i}].${label?label+'.':''}${key} is not allowed; remove it`));
    };
    check(line,legacyStyle?[...TEXT_LINE_FIELDS,'bold','italic']:TEXT_LINE_FIELDS,'');
    for(const [j,run] of (Array.isArray(line.style_runs)?line.style_runs:[]).entries())check(run,TEXT_RUN_FIELDS,`style_runs[${j}]`);
    for(const style of [line,...(Array.isArray(line.style_runs)?line.style_runs:[])])
      for(const candidate of (Array.isArray(style?.visual_font_candidates)?style.visual_font_candidates:[]))
        check(candidate,['font_family','font_weight','font_style','skew_x_deg'],'visual_font_candidates');
  }
  let normalized;
  try{normalized=prepareTextRenderInput(text);}catch(error){errors.push(...(error.errors??[error]));}
  if(errors.length)throw new AggregateError(errors,errors.map(e=>e.message).join('\n'));
  return normalized;
}
