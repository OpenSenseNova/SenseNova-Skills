// 字号、字体等样式保留未改范围；插入到完整覆盖范围内的新字继承该样式，旧选区需重新选择。
export function replaceSourceText(line,next){
 const before=Array.from(line.text),after=Array.from(next);let start=0,end=before.length,nextEnd=after.length;
 while(start<end&&start<nextEnd&&before[start]===after[start])start++;
 while(end>start&&nextEnd>start&&before[end-1]===after[nextEnd-1]){end--;nextEnd--;}
 const delta=after.length-before.length,runs=[];
 const append=(run,a,b)=>{if(b>a)runs.push({...run,start:a,end:b,text:after.slice(a,b).join('')});};
 for(const run of line.style_runs??[]){
  if(run.end<=start)append(run,run.start,run.end);
  else if(run.start>=end)append(run,run.start+delta,run.end+delta);
  else if(run.start<=start&&run.end>=end)append(run,run.start,run.end+delta);
  else {append(run,run.start,Math.min(run.end,start));append(run,Math.max(run.start,end)+delta,run.end+delta);}
 }
 line.text=next;line.style_runs=runs;delete line.selection_styles;
 if(before.filter(c=>c==='\n').length!==after.filter(c=>c==='\n').length)delete line.line_layouts;
 return line;
}
