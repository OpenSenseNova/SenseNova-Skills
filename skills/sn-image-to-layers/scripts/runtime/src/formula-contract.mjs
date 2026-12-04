import {runEffects,lineEffects} from './text-effects.mjs';
import {selectionStyles} from './text-selection.mjs';
export const FORMULA_VERSION=4;
export const isFormula=line=>line?.content_type==='formula';

// 公式仍占一个文字条目，text 保存 LaTeX 源码；不接受普通字符片段拼接公式。
export function formulaInput(line) {
  if(typeof line.text!=='string'||!line.text.trim()||line.text.length>10000)throw Error('invalid_formula: LaTeX source is required (maximum 10000 characters)');
  if(/^(\$|\\\(|\\\[)|\$$/.test(line.text.trim()))throw Error('invalid_formula: omit math delimiters');
  if(line.style_runs?.length)throw Error('invalid_formula: use LaTeX structure, not style_runs');
  if(!Array.isArray(line.bbox)||line.bbox.length!==4||!line.bbox.every(Number.isFinite)||line.bbox[2]<=0||line.bbox[3]<=0)throw Error('invalid_formula_bbox');
  if(!Number.isFinite(line.font_size_px)||line.font_size_px<=0||line.font_size_px>2048)throw Error('invalid_formula_size');
  if(!/^#[\da-f]{6}$/i.test(line.color))throw Error('invalid_formula_color');
  if(line.baseline_y!=null&&!Number.isFinite(line.baseline_y))throw Error('invalid_formula_baseline');
  if(!['inline','display'].includes(line.math_style??'display'))throw Error('invalid_formula_style');
  if(!['left','center','right'].includes(line.align??'left'))throw Error('invalid_formula_alignment');
  if(!Number.isFinite(line.rotation_deg??0)||!Number.isFinite(line.skew_x_deg??0)||Math.abs((line.skew_x_deg??0)%180)===90)throw Error('invalid_formula_transform');
  if(!Number.isFinite(line.fill_opacity??1)||(line.fill_opacity??1)<0||(line.fill_opacity??1)>1)throw Error('invalid_formula_opacity');
  for(const key of ['letter_spacing_px','baseline_shift_px','word_spacing_px'])if(line[key])throw Error('invalid_formula: '+key+' must be expressed in LaTeX');
  if(line.text_transform&&line.text_transform!=='none')throw Error('unsupported_formula_effect: text_transform');
  if(line.fill_pattern&&line.fill_gradient)throw Error('invalid_formula: choose one fill');
  runEffects(line);lineEffects(line);selectionStyles(line);
  if(line.text_decoration?.length)throw Error('unsupported_formula_effect: text_decoration requires decoration metrics');
  return {...line,content_type:'formula',math_style:line.math_style??'display',align:line.align??'left',rotation_deg:line.rotation_deg??0,skew_x_deg:line.skew_x_deg??0,fill_opacity:line.fill_opacity??1};
}
