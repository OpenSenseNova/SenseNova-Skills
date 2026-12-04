import {mathjax} from 'mathjax-full/js/mathjax.js';
import {TeX} from 'mathjax-full/js/input/tex.js';
import {SVG} from 'mathjax-full/js/output/svg.js';
import {liteAdaptor} from 'mathjax-full/js/adaptors/liteAdaptor.js';
import {RegisterHTMLHandler} from 'mathjax-full/js/handlers/html.js';
import 'mathjax-full/js/input/tex/ams/AmsConfiguration.js';
import 'mathjax-full/js/input/tex/color/ColorConfiguration.js';
import {ColorModel} from 'mathjax-full/js/input/tex/color/ColorUtil.js';
import {formulaInput,FORMULA_VERSION} from './formula-contract.mjs';
import {withFormulaSourceMap} from './formula-source-map.mjs';
import {nativeFormulaTree} from './formula-native.mjs';
import {paintFragment} from './text-paint.mjs';
import {selectionContract,sourceRevision} from './text-selection.mjs';

const adaptor=liteAdaptor();
RegisterHTMLHandler(adaptor);
const xml=s=>String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&apos;'}[c]));

class FormulaColorModel extends ColorModel {
  normalizeColor(model,value) {
    if(model!=='HTML')return super.normalizeColor(model,value);
    const hex=value.trim();
    if(!/^[\da-f]{6}$/i.test(hex))throw Error('invalid_formula: HTML color requires six hexadecimal digits');
    return '#'+hex;
  }
}

export function layoutFormula(input) {
  const line=formulaInput(input);
  for(const selection of line.selection_styles??[])for(const token of line.text.matchAll(/\\[A-Za-z]+/g)){
    const start=Array.from(line.text.slice(0,token.index)).length,end=start+token[0].length;
    if(selection.start>start&&selection.start<end||selection.end>start&&selection.end<end)
      throw Error('invalid_text_selection: range splits a LaTeX command');
  }
  // 每次独立解析，禁用动态包加载、HTML、链接及错误降级，避免跨公式宏污染。
  const tex=new TeX({packages:['base','ams','color'],maxMacros:1000,maxBuffer:10000,formatError:(_,error)=>{throw Error('invalid_formula: '+error.message);}});
  // xcolor 的 HTML 仅表示六位颜色值，不启用 MathJax 的 HTML 扩展。
  tex.parseOptions.packageData.get('color').model=new FormulaColorModel();
  const document=mathjax.document('',{InputJax:tex,OutputJax:new SVG({fontCache:'none'}),
    compileError:(_,__,error)=>{throw error;},typesetError:(_,__,error)=>{throw error;}});
  const {result:node,sourceMap}=withFormulaSourceMap(tex,line.text,()=>document.convert(line.text,{display:line.math_style==='display'}));
  const svg=adaptor.firstChild(node);
  const [vx,vy,vw,vh]=adaptor.getAttribute(svg,'viewBox').split(/\s+/).map(Number);
  if(![vx,vy,vw,vh].every(Number.isFinite)||vw<=0||vh<=0)throw Error('invalid_formula: empty output');
  const scale=line.font_size_px/1000,width=vw*scale,height=vh*scale;
  const [left,top,boxWidth]=line.bbox;
  const x=left+(line.align==='center'?(boxWidth-width)/2:line.align==='right'?boxWidth-width:0)-vx*scale;
  const baseline=line.baseline_y??top-vy*scale;
  const angle=line.rotation_deg*Math.PI/180,tan=Math.tan(line.skew_x_deg*Math.PI/180);
  const corners=[[vx,vy],[vx+vw,vy],[vx,vy+vh],[vx+vw,vy+vh]].map(([a,b])=>{
    const xx=(a+b*tan)*scale,yy=b*scale;
    return [x+xx*Math.cos(angle)-yy*Math.sin(angle),baseline+xx*Math.sin(angle)+yy*Math.cos(angle)];
  });
  const bounds=[Math.min(...corners.map(p=>p[0])),Math.min(...corners.map(p=>p[1])),Math.max(...corners.map(p=>p[0])),Math.max(...corners.map(p=>p[1]))];
  const markup=`<g data-content-type="formula" data-formula-version="${FORMULA_VERSION}" aria-label="${xml(line.text)}" color="${line.color}" transform="translate(${x} ${baseline}) rotate(${line.rotation_deg}) skewX(${line.skew_x_deg}) scale(${scale})">${adaptor.innerHTML(svg)}</g>`;
  const native_math=nativeFormulaTree(tex.parseOptions.root,line);
  const cx=(vx+vw/2)*scale,cy=(vy+vh/2)*scale;
  native_math.frame={x:x+cx*Math.cos(angle)-cy*Math.sin(angle)-width/2,
    y:baseline+cx*Math.sin(angle)+cy*Math.cos(angle)-height/2,width,height,rotation_deg:line.rotation_deg};
  return {markup,bounds,width,height,baseline,native_math,source:{format:'latex',latex:line.text,math_style:line.math_style},
    ...selectionContract(line),source_map:sourceMap,renderer:'mathjax-3.2.2-svg',version:FORMULA_VERSION};
}

export function formulaSVG(input,{id,pageOrigin=[0,0]}={}) {
  const layout=layoutFormula(input),line=formulaInput(input);
  const painted=paintFragment(layout,{...line,page_origin:pageOrigin},id??'formula-'+sourceRevision(JSON.stringify(input)).slice(0,16));
  if(id)painted.markup='<g data-formula-id="'+id+'">'+painted.markup+'</g>';
  return {...layout,...painted,ink_bounds:layout.bounds};
}
