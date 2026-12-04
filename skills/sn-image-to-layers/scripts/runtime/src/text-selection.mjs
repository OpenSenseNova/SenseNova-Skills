import {createHash} from 'node:crypto';
import {lineEffects,runEffects} from './text-effects.mjs';

export const SELECTION_VERSION=1;
export const TEXT_SELECTION_GUIDANCE='普通文字局部字效使用行级 selection_styles:[{id,text,paint}]，重复片段加数字 occurrence（从 1 开始）；程序按当前行或完整段落原文精确定位并绑定源码。公式的 selection_styles 仍填 {id,start,end,text,source_text,paint}，start/end 为 LaTeX 源码码点范围，text 等于选中源码，source_text 为完整源码。id 在该行内唯一。paint 支持 color、fill_opacity、stroke、fill_gradient、fill_pattern、text_shadow、text_decoration 及其颜色/粗细/偏移，结构与行级字效一致；不写字体或字号。范围不得切断命令或字形簇，允许包含/不相交，不允许交叉重叠；嵌套局部逐属性覆盖，阴影替换而不重复叠加。渐变使用内容本体外框的原图坐标。旧 style_runs 继续读取；新增局部视觉效果不写入 style_runs，不为公式另设样式字段。';
export const sourceRevision=text=>createHash('sha256').update(text).digest('hex');
export const PAINT_FIELDS=['color','fill_opacity','stroke','fill_gradient','fill_pattern','text_shadow','text_decoration',
  'text_decoration_color','text_decoration_thickness_px','text_decoration_offset_px'];
const object=v=>v!==null&&typeof v==='object'&&!Array.isArray(v);
const fail=message=>{throw Error('invalid_text_selection: '+message);};

// 只在模型写入普通文字时解析片段。执行、编辑与导出继续读取经过校验的码点区间。
function authoredRange(chars,entry){
  const {text,occurrence,start,end}=entry;
  if(typeof text!=='string'||text.length===0)throw Error('expected a nonempty exact text fragment');
  const fragment=Array.from(text),matches=[];
  for(let i=chars.indexOf(fragment[0]);i!==-1;i=chars.indexOf(fragment[0],i+1)){
    if(fragment.every((char,offset)=>chars[i+offset]===char))matches.push(i);
  }
  const quoted=JSON.stringify(text);
  if(!matches.length)throw Error('no exact match for '+quoted+'; copy the original spaces, punctuation and line breaks');
  let at;
  if(occurrence!==undefined){
    if(!Number.isSafeInteger(occurrence)||occurrence<1||occurrence>matches.length)
      throw Error('occurrence for '+quoted+' must be an integer from 1 to '+matches.length);
    at=matches[occurrence-1];
  }else if(matches.length===1)at=matches[0];
  else if(matches.includes(start)&&end===start+fragment.length)at=start;
  else throw Error(quoted+' appears '+matches.length+' times; specify numeric occurrence starting at 1');
  return {start:at,end:at+fragment.length};
}

export function resolveAuthoredTextRanges(lines,location){
  const issues=[];
  if(!Array.isArray(lines))return issues;
  for(const [i,line] of lines.entries()){
    if(typeof line?.text!=='string'||line.content_type==='formula')continue;
    const chars=Array.from(line.text);
    for(const field of ['style_runs','selection_styles']){
      if(!Array.isArray(line[field]))continue;
      const previousIssues=issues.length;
      const entries=line[field].map((entry,j)=>{
        if(!object(entry))return entry;
        // 旧版只含区间的字体样式继续交给原有校验器检查。
        if(field==='style_runs'&&entry.text===undefined&&entry.occurrence===undefined
          &&Number.isInteger(entry.start)&&Number.isInteger(entry.end))return entry;
        try{
          const resolved={...entry,...authoredRange(chars,entry)};
          delete resolved.occurrence;
          if(field==='selection_styles'){
            const revision=sourceRevision(line.text);
            if((entry.source_revision!==undefined&&entry.source_revision!==revision)
              ||(entry.source_text!==undefined&&entry.source_text!==line.text))throw Error('source revision changed; select the current text again');
            if(entry.source_text===undefined)resolved.source_revision=revision;
          }
          return resolved;
        }catch(error){
          issues.push(Error(location+'['+i+'].'+field+'['+j+']: '+error.message));
          return entry;
        }
      });
      // 定位失败的数组已有逐项错误。验证其他字段时保留原条目编号供局部纠错。
      line[field]=issues.length===previousIssues?entries:[];
    }
  }
  return issues;
}

// 选区绑定完整源码修订；类型适配器另行检查这些逻辑范围是否能够对应完整字形。
export function selectionStyles(line) {
  const entries=line.selection_styles??[];
  if(!Array.isArray(entries))fail('selection_styles must be an array');
  const revision=sourceRevision(line.text),chars=Array.from(line.text),ids=new Set();
  return entries.map((entry,index)=>{
    if(!object(entry))fail('entry must be an object');
    for(const key of Object.keys(entry))if(!['id','start','end','text','source_revision','source_text','paint'].includes(key))fail('unknown field '+key);
    const {start,end}=entry;
    if(!Number.isInteger(start)||!Number.isInteger(end)||start<0||end<=start||end>chars.length)fail('range outside source');
    if(entry.text!==chars.slice(start,end).join(''))fail('selected text does not match source');
    if(entry.source_revision!==undefined?entry.source_revision!==revision:entry.source_text!==line.text)
      fail('source revision changed; select the content again');
    if(typeof entry.id!=='string'||!/^[A-Za-z0-9_-]+$/.test(entry.id)||ids.has(entry.id))fail('selection id must be unique');
    ids.add(entry.id);
    if(!object(entry.paint)||!Object.keys(entry.paint).length)fail('paint must be a nonempty object');
    for(const key of Object.keys(entry.paint))if(!PAINT_FIELDS.includes(key))fail('unsupported paint property '+key);
    if(entry.paint.color!==undefined&&!/^#[\da-f]{6}$/i.test(entry.paint.color))fail('color must be #RRGGBB');
    if(entry.paint.fill_pattern&&entry.paint.fill_gradient)fail('choose one selection fill');
    const normalized={...runEffects(entry.paint),...lineEffects(entry.paint)};
    const paint=Object.fromEntries(Object.keys(entry.paint).map(key=>[key,normalized[key]??entry.paint[key]]));
    for(const previous of entries.slice(0,index)){
      const cross=previous.start<start&&start<previous.end&&previous.end<end||start<previous.start&&previous.start<end&&end<previous.end;
      if(cross)fail('crossing ranges are not supported; use nested or disjoint ranges');
    }
    const {source_text,...rest}=entry;
    return {...rest,source_revision:revision,paint};
  });
}

export function selectionContract(line) {
  const styles=selectionStyles(line);
  if(line.content_id!==undefined&&(typeof line.content_id!=='string'||!line.content_id.trim()))
    fail('content_id must be a nonempty string');
  return {selection_version:SELECTION_VERSION,content_id:line.content_id??'content-'+sourceRevision(JSON.stringify([line.text,line.bbox,line.baseline_y])).slice(0,16),
    source_revision:sourceRevision(line.text),selection_styles:styles};
}

export function validateSelectionMap(styles,units) {
  for(const selection of styles){
    let found=false;
    for(const unit of units){
      if(unit.start==null||unit.end==null)continue;
      if(unit.end<=selection.start||unit.start>=selection.end)continue;
      if(unit.start<selection.start||unit.end>selection.end){
        if(unit.token===false)continue;
        fail('range splits a shaped cluster or a structural expression');
      }
      found=true;
    }
    if(!found)fail('range has no mapped drawable content');
  }
}

// 渐变、材质与显式纯色共享覆盖规则，SVG 和数学树不得各自解释。
export function selectionPaint(base,patch,asset){
  const result={...base,...patch};
  if(patch.color!==undefined&&!patch.fill_gradient&&!patch.fill_pattern)
    Object.assign(result,{fill_gradient:null,fill_pattern:null,pattern_asset:null});
  if(Object.hasOwn(patch,'fill_pattern')){
    result.pattern_asset=asset??null;
    if(patch.fill_pattern)result.fill_gradient=null;
  }
  if(patch.fill_gradient)Object.assign(result,{fill_pattern:null,pattern_asset:null});
  return result;
}
