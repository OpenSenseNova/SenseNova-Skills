// 转录和模型区间始终基于源字符；字体检索、emoji 切分和绘制使用显示字符的码点区间。
export function displayText(text){
  if(!text.lines.some(l=>l.style_runs?.some(s=>s.text_transform)))return text;
  const boundaries=[];
  const lines=text.lines.map((line,i)=>{
    if(!line.style_runs?.some(s=>s.text_transform))return line;
    const chars=Array.from(line.text),lower=Array.from(line.text.toLowerCase()),offsets=[0];
    let lowerIndex=0;
    const runs=line.style_runs.map(span=>{
      let shown='';
      for(let k=span.start;k<span.end;k++){
        const c=chars[k],lowerSize=Array.from(c.toLowerCase()).length;
        let value=c;
        if(span.text_transform==='uppercase'||(span.text_transform==='capitalize'&&(k===0||/\s/u.test(chars[k-1]))))value=c.toUpperCase();
        if(span.text_transform==='lowercase')value=lower.slice(lowerIndex,lowerIndex+lowerSize).join('');
        lowerIndex+=lowerSize;
        offsets.push(offsets[k]+Array.from(value).length);
        shown+=value;
      }
      return {...span,text:shown,start:offsets[span.start],end:offsets[span.end]};
    });
    boundaries[i]=offsets;
    return {...line,source_text:line.text,source_boundaries:offsets,text:runs.map(s=>s.text).join(''),style_runs:runs};
  });
  const inferred_ranges=text.inferred_ranges.map(range=>{
    const map=boundaries[range.line];
    return map?{...range,start:map[range.start],end:map[range.end]}:range;
  });
  return {...text,source_content:text.content,content:lines.map(l=>l.text).join('\n'),inferred_ranges,lines};
}
