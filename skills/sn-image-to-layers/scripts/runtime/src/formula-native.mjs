import {selectionStyles,selectionPaint} from './text-selection.mjs';
import {runEffects,lineEffects} from './text-effects.mjs';

// 复用 SVG 的同一次 MathJax 解析，样式按通用源码选区合并；不改写 LaTeX。
export function nativeFormulaTree(root,line) {
  const selections=selectionStyles(line).sort((a,b)=>(b.end-b.start)-(a.end-a.start));
  const visit=node=>{
    const attrs=node.attributes,raw=attrs?.get('mathsize')??'normal';
    const match=String(raw).match(/^([0-9.]+)em$/),ratio=raw==='normal'||raw==='1'?1:match?Number(match[1]):NaN;
    if(!Number.isFinite(ratio))throw Error('Unsupported native math size: '+raw);
    const sourceStart=attrs?.getExplicit('data-source-start'),sourceEnd=attrs?.getExplicit('data-source-end');
    const start=sourceStart===undefined?null:Number(sourceStart),end=sourceEnd===undefined?null:Number(sourceEnd);
    const paint={color:line.color,...runEffects(line),...lineEffects(line),...(line.pattern_asset?{pattern_asset:line.pattern_asset}:{})};
    const inheritedColor=attrs?.get('mathcolor');
    if(inheritedColor&&inheritedColor!=='')paint.color=inheritedColor;
    for(const selection of selections){
      if(start!==null&&start>=selection.start&&end<=selection.end){
        Object.assign(paint,selectionPaint(paint,selection.paint,line.selection_assets?.[selection.id]));
      }else if(node.isToken&&start!==null&&start<selection.end&&end>selection.start)
        throw Error('Native math selection splits one token');
    }
    return {kind:node.kind,attributes:attrs?.getAllAttributes()??{},font_size_px:line.font_size_px*ratio,
      mathvariant:attrs?.get('mathvariant'),scriptlevel:attrs?.get('scriptlevel'),start,end,paint,
      ...(node.isToken?{text:node.getText()}:{children:(node.childNodes??[]).map(visit)})};
  };
  try{return {version:1,source:line.text,tree:visit(root)};}
  catch(error){return {version:1,source:line.text,unsupported_reason:error.message};}
}
