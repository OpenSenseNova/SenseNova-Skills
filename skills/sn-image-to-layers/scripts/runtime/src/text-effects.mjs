// 文字效果的唯一归一化入口：语义对齐 SVG/CSS，长度沿用原图像素。
// 省略即无效果；规范化结果只保留非默认值，无效果文字的执行输入保持不变。
import {normalizePattern} from './material-fill.mjs';
const object=value=>value!==null&&typeof value==='object'&&!Array.isArray(value);
const fail=message=>{throw Error('invalid_text_effect: '+message);};
const color=(value,label)=>{if(typeof value!=='string'||!/^#[\da-f]{6}$/i.test(value))fail(`${label} must be #RRGGBB`);return value;};
const finite=(value,label)=>{if(!Number.isFinite(value))fail(`${label} must be a finite number`);return value;};
const opacity=(value,label)=>{if(value===undefined)return 1;finite(value,label);if(value<0||value>1)fail(`${label} must be within 0-1`);return value;};
const keys=(value,allowed,label)=>{for(const key of Object.keys(value))if(!allowed.includes(key))fail(`${label}.${key} is not supported`);};

export const TEXT_SHADOW_LIMIT=2;
export const TEXT_DECORATIONS=['underline','line-through','overline'];
// 阴影挂在整行外组；字面可由片段独立覆盖。
export const TEXT_RUN_EFFECTS=['fill_opacity','stroke','text_decoration','fill_pattern','fill_gradient','word_spacing_px','text_transform','text_decoration_color','text_decoration_thickness_px','text_decoration_offset_px'];
export const TEXT_LINE_EFFECTS=[...TEXT_RUN_EFFECTS,'text_shadow','opacity'];

function stroke(value) {
  if(value==null)return undefined;
  if(!object(value))fail('stroke must be an object or null');
  keys(value,['color','gradient','width_px','opacity','paint_order'],'stroke');
  const width=finite(value.width_px,'stroke.width_px');
  if(width<=0)fail('stroke.width_px must be positive');
  const order=value.paint_order??'stroke_below';
  if(!['stroke_below','stroke_above'].includes(order))fail('stroke.paint_order must be stroke_below or stroke_above');
  const paint=gradient(value.gradient);
  return {color:color(value.color??paint?.stops[0].color,'stroke.color'),...(paint?{gradient:paint}:{}),width_px:width,opacity:opacity(value.opacity,'stroke.opacity'),paint_order:order};
}

function decoration(value) {
  if(value==null)return undefined;
  if(!Array.isArray(value)||value.some(item=>!TEXT_DECORATIONS.includes(item))||new Set(value).size!==value.length)
    fail(`text_decoration must be a unique array of ${TEXT_DECORATIONS.join('/')}`);
  return value.length?TEXT_DECORATIONS.filter(item=>value.includes(item)):undefined;
}

export function shadows(value) {
  if(value==null)return undefined;
  if(!Array.isArray(value)||value.length>TEXT_SHADOW_LIMIT)fail(`text_shadow must be an array with at most ${TEXT_SHADOW_LIMIT} item`);
  const result=value.map((shadow,index)=>{
    const label=`text_shadow[${index}]`;
    if(!object(shadow))fail(`${label} must be an object`);
    keys(shadow,['offset_x_px','offset_y_px','blur_px','spread_px','color','opacity'],label);
    const blur=shadow.blur_px??0,spread=shadow.spread_px??0;
    if(finite(spread,`${label}.spread_px`)<0)fail(`${label}.spread_px must be non-negative`);
    if(finite(blur,`${label}.blur_px`)<0)fail(`${label}.blur_px must be non-negative`);
    return {offset_x_px:finite(shadow.offset_x_px,`${label}.offset_x_px`),offset_y_px:finite(shadow.offset_y_px,`${label}.offset_y_px`),
      blur_px:blur,...(spread?{spread_px:spread}:{}),color:color(shadow.color,`${label}.color`),opacity:opacity(shadow.opacity,`${label}.opacity`)};
  });
  if(result.length===2){
    if(result[0].offset_x_px || result[0].offset_y_px)fail('two lights require a zero-offset foreground glow');
    if(result.some(s=>s.blur_px>512 || Math.abs(s.offset_x_px)>8192 || Math.abs(s.offset_y_px)>8192))fail('dual lights exceed filter bounds');
  }
  return result.length?result:undefined;
}

function point(value,label) {
  if(!Array.isArray(value)||value.length!==2)fail(`${label} must be [x,y]`);
  return value.map((item,index)=>finite(item,`${label}[${index}]`));
}

export function gradient(value) {
  if(value==null)return undefined;
  if(!object(value))fail('fill_gradient must be an object or null');
  let geometry;
  if(value.type==='radial'){
    keys(value,['type','center','radius','stops'],'fill_gradient');
    const radius=finite(value.radius,'fill_gradient.radius');
    if(radius<=0)fail('fill_gradient.radius must be positive');
    geometry={type:'radial',center:point(value.center,'fill_gradient.center'),radius};
  }else{
    keys(value,['type','start','end','stops'],'fill_gradient');
    if(value.type!=='linear')fail('fill_gradient.type must be linear');
    const start=point(value.start,'fill_gradient.start'),end=point(value.end,'fill_gradient.end');
    if(start[0]===end[0]&&start[1]===end[1])fail('fill_gradient.start and end must differ');
    geometry={type:'linear',start,end};
  }
  const stops=value.stops;
  if(!Array.isArray(stops)||stops.length<2)fail('fill_gradient.stops needs at least 2 stops');
  const result=stops.map((stop,index)=>{
    const label=`fill_gradient.stops[${index}]`;
    if(!object(stop))fail(`${label} must be an object`);
    keys(stop,['offset','color','opacity'],label);
    return {offset:finite(stop.offset,`${label}.offset`),color:color(stop.color,`${label}.color`),opacity:opacity(stop.opacity,`${label}.opacity`)};
  });
  if(result[0].offset!==0||result.at(-1).offset!==1||result.some((stop,index)=>index&&stop.offset<=result[index-1].offset))
    fail('fill_gradient.stops offsets must increase strictly from 0 to 1');
  return {...geometry,stops:result};
}

/** 行或片段可覆盖的效果；片段值整体替换行值，stroke:null、text_decoration:[] 表示取消。 */
export function runEffects(style) {
  const result={};
  const fill=opacity(style.fill_opacity,'fill_opacity');
  if(fill!==1)result.fill_opacity=fill;
  const line=stroke(style.stroke),decorations=decoration(style.text_decoration);
  if(style.word_spacing_px!=null && finite(style.word_spacing_px,'word_spacing_px')!==0)result.word_spacing_px=style.word_spacing_px;
  if(style.text_transform!=null){
    if(!['none','uppercase','lowercase','capitalize'].includes(style.text_transform))fail('invalid text_transform');
    if(style.text_transform!=='none')result.text_transform=style.text_transform;
  }
  if(style.text_decoration_color!=null)result.text_decoration_color=color(style.text_decoration_color,'text_decoration_color');
  if(style.text_decoration_thickness_px!=null){
    if(finite(style.text_decoration_thickness_px,'text_decoration_thickness_px')<=0)fail('text_decoration_thickness_px must be positive');
    result.text_decoration_thickness_px=style.text_decoration_thickness_px;
  }
  if(style.text_decoration_offset_px!=null)result.text_decoration_offset_px=finite(style.text_decoration_offset_px,'text_decoration_offset_px');
  if(style.fill_pattern)result.fill_pattern=normalizePattern(style.fill_pattern);
  if(line)result.stroke=line;
  if(decorations)result.text_decoration=decorations;
  return result;
}

/** 行级专属效果。 */
export function lineEffects(line) {
  const result={},shadow=shadows(line.text_shadow),fill=gradient(line.fill_gradient);
  const alpha=opacity(line.opacity,'opacity');
  if(alpha!==1)result.opacity=alpha;
  if(shadow)result.text_shadow=shadow;
  if(fill)result.fill_gradient=fill;
  return result;
}

export function lineOnlyEffectInRun(run) {
  return ['text_shadow','opacity'].find(key=>Object.hasOwn(run,key));
}

// 复核独立接收完整协议；测试保证规划静态模板与此段一致。
export const TEXT_EFFECTS_GUIDANCE="分辨笔画内纯色、渐变、花纹或墨迹，另看描边与字外光；按可见证据及支持字段填写，纸纹归底板。字面或闭合图元的 fill_pattern 可填 {type:\"sample\",source_box:[整页x,y,宽,高],base_color:\"#RRGGBB\"}（取样框必填，基色可选且仅辅助前景识别；框选原图目标纹理区域，每边16–2048px、面积不超过524288px；后台自动生成前景掩膜并补全大块材质，保留真实尺寸并按原图页面坐标同向平铺；不填写版本、掩膜、路径或哈希，不取邻层，不恢复透明孔洞；失败时换区域或提示色，不退回纯色或旧算法）或 {type:\"hatch\"|\"dots\",foreground,background,size_px}（两色#RRGGBB，边长整数2–96）；可按文字片段覆盖。颜色均为#RRGGBB，长度为有限的原图像素，opacity均为0–1且默认1。行级 opacity 作用于整行字面、描边、装饰线和光影合成后的结果，0 为完全透明，默认 1。word_spacing_px 只改变空格的额外推进；text_transform 可选 none、uppercase、lowercase、capitalize，只改变显示，text 和片段范围保留原始转录。可选：fill_opacity(0–1，默认1；为0须配stroke表示空心字)；stroke={color,width_px,gradient?,opacity?,paint_order?}，gradient 与 fill_gradient 同格式，用于笔画轮廓渐变，width_px>0，是以字形轮廓为中线的总线宽，可见外侧约为一半，paint_order=stroke_below(默认，描边在填充下方)或stroke_above；text_decoration=[\"underline\"|\"line-through\"|\"overline\"]，元素不重复；可选 text_decoration_color、text_decoration_thickness_px（正数）、text_decoration_offset_px（线中心距基线，正值向下），省略时线色随字面、粗细位置取字体度量；text_shadow=[{offset_x_px,offset_y_px,blur_px?,spread_px?,color,opacity?}]，最多2项，前项在上；两项时前项必须零偏移，可叠两色光晕或光晕加投影，偏移按原图方向（右、下为正，不随文字旋转），blur_px>=0且默认0，为模糊半径（0为硬边），外发光用零偏移；spread_px>=0且默认0，先扩张阴影alpha再模糊，不改变字形；fill_gradient={type:\"linear\",start:[x,y],end:[x,y],stops:[{offset,color,opacity?}]}，start/end为该行变换前本体字形外框内0–1比例坐标（[0,0]为左上），两点不同，stops至少2项，offset从0严格递增至1，径向渐变用 type=radial、center:[x,y]、radius、stops，文字半径以字面框短边为单位；有渐变时color仍填视觉主色。fill_opacity/stroke/text_decoration可在style_runs覆盖，整体替换行值，stroke:null、text_decoration:[]表示取消；渐变可覆盖片段，text_shadow仅行级，text_shadow:[]、fill_gradient:null表示取消。竖排支持列级渐变，竖排可同时用渐变填充和描边，竖排不支持text_decoration；text_decoration不与stroke或fill_gradient同用；emoji保持固定彩色字形，不施加描边、填充透明度或渐变，纯emoji行不提供fill_gradient。";

// 双层外光分别从原始 alpha 取样，按从后到前顺序合成，避免把前一层光再模糊一次。
export function lightFilter(id,lights,width,height){
  const frame=`id="${id}" filterUnits="userSpaceOnUse" primitiveUnits="userSpaceOnUse" x="0" y="0" width="${width}" height="${height}" color-interpolation-filters="sRGB"`;
  if(lights.length===1){
    const s=lights[0];
    return `<filter ${frame}><feDropShadow dx="${s.offset_x_px}" dy="${s.offset_y_px}" stdDeviation="${s.blur_px/2}" flood-color="${s.color}" flood-opacity="${s.opacity}"/></filter>`;
  }
  const branches=[...lights].reverse().map((s,i)=>
    `<feGaussianBlur in="SourceAlpha" stdDeviation="${s.blur_px/2}" result="blur${i}"/><feOffset in="blur${i}" dx="${s.offset_x_px}" dy="${s.offset_y_px}" result="offset${i}"/>`+
    `<feFlood flood-color="${s.color}" flood-opacity="${s.opacity}" result="color${i}"/><feComposite in="color${i}" in2="offset${i}" operator="in" result="light${i}"/>`);
  return `<filter ${frame}>${branches.join('')}<feMerge><feMergeNode in="light0"/><feMergeNode in="light1"/><feMergeNode in="SourceGraphic"/></feMerge></filter>`;
}
