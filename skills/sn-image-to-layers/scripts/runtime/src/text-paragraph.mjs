import {selectionContract,sourceRevision} from './text-selection.mjs';

// 段落源码始终使用码点索引；视觉空行不产生字形，但仍占据行距并保存在来源记录中。
export function expandTextParagraphs(text) {
  if(text.inferred_ranges!==undefined&&(!Array.isArray(text.inferred_ranges)||text.inferred_ranges.some(r=>!r||!Number.isInteger(r.line)||r.line<0||r.line>=text.lines.length||!Number.isInteger(r.start)||!Number.isInteger(r.end)||r.start<0||r.end<=r.start||r.end>Array.from(text.lines[r.line]?.text??'').length||r.evidence!=null&&typeof r.evidence!=='string')))throw Error('invalid_inferred_ranges');
  const lines=[],paragraphs=[],inferred=[];
  for(const [index,line] of text.lines.entries()){
    if(typeof line?.text!=='string'||line.content_type==='formula'||!line.text.includes('\n')){
      if(line?.line_height_px!==undefined&&(!Number.isFinite(line.line_height_px)||line.line_height_px<=0))throw Error('invalid_line_height');
      lines.push(line);
      for(const r of text.inferred_ranges??[])if(r.line===index)inferred.push({...r,line:lines.length-1});
      continue;
    }
    if(/[\r\t]/.test(line.text))throw Error('invalid_text_line: use explicit LF line breaks');
    if(line.baseline_path)throw Error('invalid_baseline_path: one visual line per path');
    const chars=Array.from(line.text),parts=line.text.split('\n'),contract=selectionContract(line);
    let cursor=0;
    for(const run of line.style_runs??[]){
      if(!Number.isInteger(run.start)||!Number.isInteger(run.end)||run.start<cursor||run.end<=run.start||run.end>chars.length)
        throw Error('invalid_style_ranges: paragraph range outside source or overlapping');
      if(run.text!==undefined&&run.text!==chars.slice(run.start,run.end).join(''))throw Error('text_content_mismatch: paragraph style range');
      cursor=run.end;
    }
    const height=line.line_height_px??Math.max(line.font_size_px,...(line.style_runs??[]).map(r=>r.font_size_px??line.font_size_px))*1.2;
    if(!Number.isFinite(height)||height<=0)throw Error('invalid_line_height');
    if(line.line_layouts!==undefined&&(!Array.isArray(line.line_layouts)||line.line_layouts.length!==parts.length||line.line_layouts.some(r=>!r||Object.keys(r).some(k=>!['x','baseline_y'].includes(k))||!Number.isFinite(r.x)||!Number.isFinite(r.baseline_y))))throw Error('invalid_line_layouts');
    const paragraph={content_id:contract.content_id,source_revision:sourceRevision(line.text),text:line.text,line_height_px:height,rows:[]};
    let start=0;
    for(const [row,value] of parts.entries()){
      const end=start+Array.from(value).length,vertical=line.writing_mode?.startsWith('vertical'),shift=row*height;
      const x=line.line_layouts?.[row].x??line.bbox[0]+(vertical?(line.writing_mode==='vertical-rl'?-shift:shift):0);
      const y=line.bbox[1]+(vertical?0:shift),baseline=line.line_layouts?.[row].baseline_y??(line.baseline_y??line.bbox[1]+line.font_size_px*.8)+(vertical?0:shift);
      const content_id=contract.content_id+'-row-'+row;
      paragraph.rows.push({content_id,start,end,text:value,x,baseline_y:baseline,empty:!value.trim()});
      if(value.trim()){
        const clip=r=>({...r,start:Math.max(r.start,start)-start,end:Math.min(r.end,end)-start,text:chars.slice(Math.max(r.start,start),Math.min(r.end,end)).join('')});
        const {line_layouts,line_height_px,ink_bbox,...base}=line;
        lines.push({...base,text:value,content_id,paragraph_id:line.paragraph_id??contract.content_id,
          bbox:[x,y,line.bbox[2],line.bbox[3]],baseline_y:baseline,
          source_paragraph:{content_id:contract.content_id,source_revision:paragraph.source_revision,start,end,row,line_height_px:height},
          style_runs:(line.style_runs??[]).filter(r=>r.start<end&&r.end>start).map(clip),
          selection_styles:contract.selection_styles.filter(r=>r.start<end&&r.end>start).map(r=>({...clip(r),source_revision:sourceRevision(value)}))});
        for(const r of text.inferred_ranges??[])if(r.line===index&&r.start<end&&r.end>start)inferred.push({...r,line:lines.length-1,start:Math.max(r.start,start)-start,end:Math.min(r.end,end)-start});
      }
      start=end+1;
    }
    paragraphs.push(paragraph);
  }
  if(paragraphs.length&&!lines.length)throw Error('invalid_text_line: paragraph has no visible content');
  return paragraphs.length?{...text,content:lines.map(l=>l.text).join('\n'),lines,inferred_ranges:inferred,paragraphs}:text;
}
