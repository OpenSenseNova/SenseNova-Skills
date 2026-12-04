import {expandTextParagraphs} from './text-paragraph.mjs';
import {normalizeBaselinePath} from './text-path-layout.mjs';
import {isFormula,formulaInput} from './formula-contract.mjs';
import {checkTextCapabilities} from './text-capabilities.mjs';
import {gradient,lineEffects,lineOnlyEffectInRun,runEffects} from './text-effects.mjs';
import {selectionContract} from './text-selection.mjs';

const object=value=>value!==null&&typeof value==='object'&&!Array.isArray(value);

// Angles are periodic. Reject singular shears, not visually unusual angles.
export function textAngle(angle,skew=false) {
  if(!Number.isFinite(angle))throw Error('invalid_text_transform');
  const value=angle%(skew?180:360);
  if(skew&&Math.abs(value)%180===90)throw Error('invalid_text_transform: singular shear');
  return value;
}

// Shared by planning, review replacements and execution. Estimated boxes are
// anchors, not clipping constraints; actual ink determines the output viewport.
function styleInput(style, overrides={}) {
  checkTextCapabilities(style);
  if(style.italic!==undefined&&typeof style.italic!=='boolean'||style.bold!==undefined&&typeof style.bold!=='boolean')throw Error('invalid_font_style');
  const family=style.font_family===null?'':style.font_family;
  if(typeof family!=='string'||style.font_family!==null&&!family.trim())throw Error('font_unidentified');
  const size=style.font_size_px,weight=style.font_weight,variant=style.font_style??(style.italic?'italic':'normal');
  if(!Number.isFinite(size)||size<=0)throw Error('invalid_text_size');
  if(!Number.isInteger(weight)||weight<100||weight>900||!['normal','italic'].includes(variant))throw Error('invalid_font_style');
  if(!/^#[\da-f]{6}$/i.test(style.color))throw Error('invalid_text_color');
  const spacing=style.letter_spacing_px??0,shift=style.baseline_shift_px??0,align=style.vertical_align??'baseline';
  if(!Number.isFinite(spacing))throw Error('invalid_text_layout');
  if(!Number.isFinite(shift)||!['baseline','top','middle','bottom'].includes(align))throw Error('invalid_inline_geometry');
  const candidates=style.visual_font_candidates??[];
  if(!Array.isArray(candidates))throw Error('invalid_font_candidates');
  return {font_family:family.trim(),font_size_px:size,font_weight:weight,font_style:variant,color:style.color,
    letter_spacing_px:spacing,baseline_shift_px:shift,vertical_align:align,...runEffects(style),
    visual_font_candidates:candidates.map(candidate=>{
      if(!object(candidate))throw Error('invalid_font_candidates');
      const weight=overrides.font_weight??candidate.font_weight??style.font_weight,
        variant=overrides.font_style??candidate.font_style??style.font_style??(style.italic?'italic':'normal');
      if(typeof candidate.font_family!=='string'||!candidate.font_family.trim()
        ||!Number.isInteger(weight)||weight<100||weight>900||!['normal','italic'].includes(variant))throw Error('invalid_font_candidates');
      if(candidate.weight_hint!=null&&(!Number.isInteger(candidate.weight_hint)||candidate.weight_hint<100||candidate.weight_hint>900))throw Error('invalid_font_candidates');
      return {font_family:candidate.font_family.trim(),font_weight:weight,font_style:variant,
        ...(candidate.skew_x_deg!=null?{skew_x_deg:textAngle(candidate.skew_x_deg,true)}:{}),
        ...(candidate.weight_hint!=null||candidate.font_weight!=null&&weight!==candidate.font_weight
          ?{weight_hint:candidate.weight_hint??candidate.font_weight}:{})};
    })};
}

function boxInput(box,label) {
  if(!Array.isArray(box)||box.length!==4||!box.every(Number.isFinite)||box[2]<=0||box[3]<=0)throw Error(label);
  return [...box];
}

export function prepareTextRenderInput(text) {
  if(!text||!Array.isArray(text.lines)||!text.lines.length)throw Error('Missing text reconstruction lines');
  if(text.content!==undefined&&text.content!==text.lines.map(l=>l?.text).join('\n'))throw Error('text_content_mismatch');
  text=expandTextParagraphs(text);
  checkTextCapabilities(text);
  if(text.index_unit!==undefined&&text.index_unit!=='unicode_codepoint')throw Error('invalid_style_ranges: text.index_unit, when supplied, must be unicode_codepoint');
  if(text.visible_content_complete!=null&&typeof text.visible_content_complete!=='boolean')throw Error('invalid_visible_content_complete');
  if(text.transcription_kind!=null&&!['observed','inferred'].includes(text.transcription_kind))throw Error('Invalid text transcription_kind');
  if(text.inference_basis!=null&&typeof text.inference_basis!=='string')throw Error('invalid_inference_basis');
  if(text.visible_fragments!=null&&(!Array.isArray(text.visible_fragments)
    ||text.visible_fragments.some(s=>typeof s!=='string'||!s.trim())))throw Error('invalid_visible_fragments');
  const styles=text.lines.flatMap(line=>{
    if(!object(line))return [];
    return [line,...(Array.isArray(line.style_runs)?line.style_runs:[]).map(run=>({...line,...run}))];
  });
  const mixed=['font_weight','font_style'].filter(key=>new Set(styles.map(style=>style[key])).size>1);
  const errors=[];
  const lines=Array.from(text.lines,(line,lineIndex)=>{try{
    if(line?.content_type!=null&&!['text','formula'].includes(line.content_type))throw Error('invalid_text_content_type');
    if(isFormula(line))return {...formulaInput(line),...(line.baseline_path?{baseline_path:normalizeBaselinePath(line)}:{})};
    if(!object(line)||typeof line.text!=='string'||!line.text.trim()||/[\n\r\t]/.test(line.text))throw Error('invalid_text_line');
    if(line.style_runs!=null&&!Array.isArray(line.style_runs))throw Error('invalid_style_ranges');
    const overrides=line.visual_font_candidates==null?Object.fromEntries(mixed.map(key=>[key,line[key]])):{};
    const base=styleInput({...line,visual_font_candidates:line.visual_font_candidates??text.visual_font_candidates},overrides);
    const geometry={...(line.line_height_px??line.source_paragraph?.line_height_px?{line_height_px:line.line_height_px??line.source_paragraph.line_height_px}:{}),...(line.baseline_path?{baseline_path:normalizeBaselinePath(line)}:{}),...(line.source_paragraph?{source_paragraph:line.source_paragraph}:{}),...(line.content_id?{content_id:line.content_id}:{}),bbox:boxInput(line.bbox,'invalid_text_bbox'),
      rotation_deg:textAngle(line.rotation_deg??text.rotation_deg??0),skew_x_deg:textAngle(line.skew_x_deg??text.skew_x_deg??0,true),
      skew_convention:line.skew_convention??text.skew_convention??'top_right_positive',
      writing_mode:line.writing_mode??text.writing_mode??'horizontal-tb',
      text_orientation:line.text_orientation??text.text_orientation??'mixed',align:line.align??'left'};
    if(!['top_right_positive','image_y_shear'].includes(geometry.skew_convention)
      ||!['horizontal-tb','vertical-rl','vertical-lr'].includes(geometry.writing_mode)
      ||!['mixed','upright','sideways'].includes(geometry.text_orientation))throw Error('invalid_text_transform');
    if(!['left','center','right'].includes(geometry.align))throw Error('invalid_text_layout');
    if(line.paragraph_id!=null&&(typeof line.paragraph_id!=='string'||!line.paragraph_id.trim()))throw Error('invalid_text_paragraph');
    if(line.ink_bbox!=null)geometry.ink_bbox=boxInput(line.ink_bbox,'invalid_text_ink_bbox');
    if(line.baseline_y!=null){
      if(!Number.isFinite(line.baseline_y))throw Error('invalid_text_baseline');
      geometry.baseline_y=line.baseline_y;
    }
    const chars=Array.from(line.text),runs=[];let cursor=0;
    const append=(start,end,style)=>{if(end>start)runs.push({...style,start,end,text:chars.slice(start,end).join('')});};
    const vertical=geometry.writing_mode!=='horizontal-tb',effects=lineEffects(line,{vertical});
    for(const [runIndex,run] of (line.style_runs??[]).entries()){
      const lineOnly=object(run)&&lineOnlyEffectInRun(run);
      if(lineOnly)throw Error(`invalid_text_effect: style_runs[${runIndex}].${lineOnly} is line-level only`);
      if(!object(run)||!Number.isInteger(run.start)||!Number.isInteger(run.end)||run.start<cursor||run.end<=run.start||run.end>chars.length)
        throw Error(`invalid_style_ranges: style_runs[${runIndex}] expected integer 0 <= start < end <= ${chars.length} Unicode code points, with start >= previous end ${cursor}`);
      const selected=chars.slice(run.start,run.end).join('');
      if(run.text!==undefined&&run.text!==selected)
        throw Error(`text_content_mismatch: style_runs[${runIndex}] [${run.start},${run.end}) selects ${JSON.stringify(selected)}, declared text ${JSON.stringify(run.text)}; check the source text and range`);
      const overrides=run.visual_font_candidates==null?Object.fromEntries(['font_weight','font_style']
        .filter(key=>run[key]!=null&&run[key]!==base[key]).map(key=>[key,run[key]])):{};
      append(cursor,run.start,base);
      if(run.fill_pattern&&run.fill_gradient)throw Error('invalid_text_effect: choose one run fill');
      const style={...base,font_family:base.font_family||null,...run};
      if(run.fill_gradient)delete style.fill_pattern;
      const span=styleInput(style,overrides);
      if(run.stroke?.gradient)span.local_stroke_gradient=true;
      if(Object.hasOwn(run,'fill_gradient'))span.span_gradient=gradient(run.fill_gradient)??null;
      else if(run.fill_pattern)span.span_gradient=null;
      append(run.start,run.end,{...span,font_size_inherited:run.font_size_px==null});
      cursor=run.end;
    }
    append(cursor,chars.length,base);
    if(line.fill_pattern&&effects.fill_gradient)throw Error('invalid_text_effect: choose one line fill');
    if(runs.some(span=>span.fill_pattern&&((Object.hasOwn(span,'span_gradient')?span.span_gradient:effects.fill_gradient)||span.text_decoration)))throw Error('fill_pattern conflicts with gradient or decoration');
    if(runs.some(span=>span.fill_opacity===0&&!span.stroke))throw Error('invalid_text_effect: fill_opacity 0 requires stroke (hollow text)');
    // SVG 装饰线随文字填充与描边绘制，v1 不开放与渐变或描边同用。
    if(runs.some(span=>span.text_decoration&&(span.stroke||span.span_gradient||effects.fill_gradient)))
      throw Error('unsupported_text_effect_combination: text_decoration with stroke or fill_gradient');
    if(vertical&&runs.some(span=>span.text_decoration))throw Error('unsupported_vertical_text_effect: text_decoration');
    if(runs.some(span=>!span.font_family&&!span.visual_font_candidates.length))throw Error('font_unidentified: missing primary font and visual candidates');
    for(const run of runs)for(const [i,candidate] of run.visual_font_candidates.entries())
      if(candidate.skew_x_deg!=null&&candidate.skew_x_deg!==(base.visual_font_candidates[i]?.skew_x_deg??geometry.skew_x_deg))throw Error('conflicting_inline_candidate_transform');
    return {...base,...geometry,...effects,...(line.selection_styles?.length?selectionContract(line):{}),text:line.text,paragraph_id:line.paragraph_id,style_runs:runs,
      content_status:text.transcription_kind==='inferred'?'partial':'readable'};
  }catch(error){errors.push(Error(`lines[${lineIndex}]: ${error.message}`,{cause:error}));return null;}});
  if(errors.length)throw new AggregateError(errors,errors.map(e=>e.message).join('\n'));
  const content=lines.map(line=>line.text).join('\n');
  if(text.content!==undefined&&text.content!==content)throw Error('text_content_mismatch');
  const inferred=text.inferred_ranges??[];
  if(!Array.isArray(inferred)||inferred.some(r=>!object(r)||!Number.isInteger(r.line)||r.line<0||r.line>=lines.length
    ||!Number.isInteger(r.start)||!Number.isInteger(r.end)||r.start<0||r.end<=r.start||r.end>Array.from(lines[r.line].text).length
    ||r.evidence!=null&&typeof r.evidence!=='string'))throw Error('invalid_inferred_ranges');
  return {...text,content,index_unit:'unicode_codepoint',lines,inferred_ranges:inferred};
}
