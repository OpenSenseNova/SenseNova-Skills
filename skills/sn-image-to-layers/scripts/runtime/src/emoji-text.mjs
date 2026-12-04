const graphemes=new Intl.Segmenter('und',{granularity:'grapheme'});
const emoji=/^\p{RGI_Emoji}$/v;

// 先按整行划分字符簇，样式边界不能把 VS16、肤色或 ZWJ 序列拆开。
export function splitEmojiRuns(text){
  return {...text,lines:text.lines.map(line=>{
    const clusters=[];let offset=0;
    for(const {segment} of graphemes.segment(line.text)){
      const end=offset+Array.from(segment).length;
      if(emoji.test(segment))clusters.push({text:segment,start:offset,end});
      offset=end;
    }
    for(const cluster of clusters)if(!line.style_runs.some(s=>s.start<=cluster.start&&s.end>=cluster.end))
      throw Object.assign(Error('emoji_style_boundary_conflict'),{details:{start:cluster.start,end:cluster.end,text:cluster.text}});
    const chars=Array.from(line.text),runs=[];
    for(const span of line.style_runs){
      let start=span.start;
      for(const cluster of clusters.filter(c=>c.start>=span.start&&c.end<=span.end)){
        if(start<cluster.start)runs.push({...span,start,end:cluster.start,text:chars.slice(start,cluster.start).join('')});
        // 固定彩色字形不施加描边与填充透明度；装饰线和行级阴影仍作用于整行。
        const {stroke,fill_opacity,span_gradient,fill_pattern,...style}=span;
        runs.push({...style,...cluster,emoji:true,visual_font_candidates:[]});
        start=cluster.end;
      }
      if(start<span.end)runs.push({...span,start,text:chars.slice(start,span.end).join('')});
    }
    // 渐变只填充普通字形；整行都是固定彩色 emoji 时没有可填充的本体，明确失败而不是静默忽略。
    if(line.fill_gradient&&runs.every(span=>span.emoji))
      throw Object.assign(Error('unsupported_emoji_text_effect'),{details:{effect:'fill_gradient',text:line.text}});
    return {...line,style_runs:runs};
  })};
}
