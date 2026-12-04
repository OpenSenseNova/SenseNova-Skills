import {multiply} from './masked-material.mjs';
import {lightFilter} from './text-effects.mjs';
import {patternDefinition} from './material-fill.mjs';
const xml=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&apos;'}[c]));
const matrix=value=>value?` transform="matrix(${value.join(' ')})"`:'';
// 效果属性与 Python 绘制同一规范：描边以轮廓为中线、圆角连接；渐变与阴影引用本文件内唯一 ID。
const paint=(span,fill,outline)=>{
  const stroke=!span.emoji&&span.stroke;
  return `fill="${fill}"${!span.emoji&&span.fill_opacity!=null&&span.fill_opacity!==1?` fill-opacity="${span.fill_opacity}"`:''}`
    +(stroke?` stroke="${outline??stroke.color}" stroke-width="${stroke.width_px}" stroke-linejoin="round"${stroke.opacity!==1?` stroke-opacity="${stroke.opacity}"`:''}${stroke.paint_order==='stroke_below'?' paint-order="stroke"':''}`:'')
    +(span.text_decoration?.length&&!span.decoration_bands?.length?` text-decoration="${span.text_decoration.join(' ')}"`:'');
};
function underlineAttributes(span){
  // 局部选区的下划线没有字体度量带，同样用原生下划线承载颜色和粗细。
  const underline=span.decoration_bands?.length?span.decoration_bands.some(b=>b.kind==='underline'):span.text_decoration?.includes('underline');
  if(!underline || span.text_decoration_offset_px!=null)return '';
  return `data-native-underline="true" `+(span.text_decoration_color?`data-underline-color="${span.text_decoration_color}" `:'')
    +(span.text_decoration_thickness_px!=null?`data-underline-width="${span.text_decoration_thickness_px}" `:'');
}
const attributes=(span,fill=span.color,outline,filter)=>`${filter?`filter="url(#${filter})" `:''}${span.decoration_bands?.length?`data-decoration-kinds="${span.text_decoration.join(' ')}" `:''}${underlineAttributes(span)}${span.text_transform?`data-text-transform="${span.text_transform}" `: ''}${span.emoji?'data-emoji="true" ':''}font-family="font-${span.font_sha256}" font-size="${span.font_size_px}" font-weight="${span.font_weight}" font-style="${span.font_style}" letter-spacing="${span.letter_spacing_px??0}"${span.word_spacing_px?` word-spacing="${span.word_spacing_px}"`:''} ${paint(span,fill,outline)} style="font-optical-sizing:none;font-variation-settings:${xml(Object.entries(span.font_axes??{}).map(([k,v])=>`'${k}' ${v}`).join(','))};${span.emoji?'font-variant-ligatures:normal;font-feature-settings:&quot;ccmp&quot; 1;':''}${span.vertical_glyph&&!span.emoji?`font-feature-settings:&quot;vert&quot; 1,&quot;vrt2&quot; ${span.vertical_features&&!span.vertical_features.includes('vrt2')?0:1};`:''}"`;

export function textLineSVG(line,ids={}){
  const spans=line.style_runs?.length?line.style_runs:[line];
  function fill(span,key){
    if(span.emoji)return span.color;
    if(ids.local?.has(key))return `url(#${ids.local.get(key)})`;
    if(span.pattern_asset)return `url(#${ids.patterns.get(key)??ids.patterns.get(span.pattern_asset.sha256)})`;
    if(ids.fill && span.span_gradient!==null)return `url(#${ids.fill})`;
    return span.color;
  }
  const outline=i=>ids.outlines?.has(i)?`url(#${ids.outlines.get(i)})`:undefined;
  const filter=i=>ids.filters?.get(i);
  const source=line.source_text!=null?` data-source-text="${xml(line.source_text)}"`:'';
  let markup;
  if(line.glyph_layout)markup=`<g${matrix(line.transform)} aria-label="${xml(line.text)}"${source}>${line.glyph_layout.map((g,i)=>{const span={...spans[g.span_index],...g};return `<text x="${g.x}" y="${g.baseline}"${matrix(g.transform)} ${attributes(span,fill(span,i),outline(i),filter(i))}><tspan>${xml(g.text)}</tspan></text>`;}).join('')}</g>`;
  else {
    const decorated=spans.some(s=>s.decoration_bands?.length);
    const children=spans.map((span,i)=>`<tspan${decorated?` data-decoration-run="${i}"`:''} y="${line.baseline+(span.baseline_offset_px??0)}"${line.layout_content===line.text&&Number.isFinite(span.x_offset)?` x="${line.x+span.x_offset}"`:''} ${attributes(span,fill(span,i),outline(i),filter(i))}>${xml(span.text)}</tspan>`).join('');
    markup=`<text data-text-block="true"${source} x="${line.x}" y="${line.baseline}"${matrix(line.transform)} style="white-space:pre;${spans.length>1&&!line.glyph_fallback_preserve_shaping||spans.some(s=>s.letter_spacing_px)?'font-kerning:none;font-variant-ligatures:none;':''}">${children}</text>`;
  }
  if(spans.some(s=>s.decoration_bands?.length)){
    const below=[],above=[];
    for(const [index,span] of spans.entries())for(const band of span.decoration_bands??[]){
      if(band.width<=0)continue;
      const x=line.x+span.x_offset,y=line.baseline+(span.baseline_offset_px??0)+band.dy;
      const rect=`<rect data-decoration-span="${index}" data-decoration-kind="${band.kind}"${band.kind==='underline'&&span.text_decoration_offset_px==null?' data-native-underline="true"':''}${span.text_decoration_offset_px==null?' data-font-offset="true"':''}${span.text_decoration_thickness_px==null?' data-font-thickness="true"':''}${span.text_decoration_color?'':' data-follow-fill="true"'} x="${x}" y="${y}" width="${band.width}" height="${band.height}" fill="${span.text_decoration_color??span.color}" fill-opacity="${span.fill_opacity??1}"${matrix(line.transform)}/>`;
      (band.kind==='line-through'?above:below).push(rect);
    }
    markup=`<g data-decorated-line="true">${below.join('')}${markup}${above.join('')}</g>`;
  }
  // 阴影放在不带变换的外层，偏移和模糊均为页面像素方向。
  const alpha=line.opacity==null||line.opacity===1?'':` opacity="${line.opacity}"`;
  if(alpha)return `<g data-line-opacity="true"${alpha}${ids.shadow?` filter="url(#${ids.shadow})"`:''}>${markup}</g>`;
  return ids.shadow?`<g filter="url(#${ids.shadow})">${markup}</g>`:markup;
}

function gradientPoints(g,[x,y,r,b]){
  const w=r-x,h=b-y,at=([u,v])=>[x+u*w,y+v*h];
  return g.type==='radial'?[...at(g.center),g.radius*Math.min(w,h)]:[...at(g.start),...at(g.end)];
}

function gradientDefinition(id,g,points){
  const radial=g.type==='radial',tag=radial?'radialGradient':'linearGradient';
  const names=radial?['cx','cy','r']:['x1','y1','x2','y2'];
  const source=radial?` data-center-x="${g.center[0]}" data-center-y="${g.center[1]}" data-radius="${g.radius}"`:'';
  const coords=names.map((name,i)=>`${name}="${points[i]}"`).join(' ');
  const stops=g.stops.map(s=>
    `<stop offset="${s.offset}" stop-color="${s.color}"${s.opacity!==1?` stop-opacity="${s.opacity}"`:''}/>`).join('');
  return `<${tag} id="${id}" gradientUnits="userSpaceOnUse" ${coords}${source}>${stops}</${tag}>`;
}

function lineDefinitions(line,ids,width,height){
  const defs=[];
  if(ids.shadow)defs.push(lightFilter(ids.shadow,line.text_shadow,width,height));
  if(ids.fill)defs.push(gradientDefinition(ids.fill,line.fill_gradient,gradientPoints(line.fill_gradient,line.gradient_box)));
  return defs.join('');
}

function textBlockMarkup(lines,ids){
  const result=[];
  for(let i=0;i<lines.length;){
    const first=lines[i];
    const eligible=line=>line.paragraph_id&&line.glyph_layout?.length>1
      &&['vertical-lr','vertical-rl'].includes(line.writing_mode)
      &&!line.rotation_deg&&!line.skew_x_deg&&line.glyph_layout.every(g=>!g.sideways);
    let end=i+1;
    if(eligible(first))while(end<lines.length&&eligible(lines[end])
      &&lines[end].paragraph_id===first.paragraph_id&&lines[end].writing_mode===first.writing_mode)end++;
    const group=lines.slice(i,end),direction=first.writing_mode==='vertical-lr'?1:-1;
    const ordered=group.every((l,j)=>!j||(l.rendered_ink_bbox[0]-group[j-1].rendered_ink_bbox[0])*direction>0);
    if(group.length>1&&ordered){
      const columns=group.map((line,j)=>{
        const box=line.rendered_ink_bbox,steps=line.glyph_layout.map(g=>g.advance);
        return `<g data-vertical-column="true" data-column-x="${box[0]}" data-column-y="${box[1]}" data-column-width="${box[2]}" data-column-step="${steps.reduce((a,b)=>a+b,0)/steps.length}">${textLineSVG(line,ids[i+j])}</g>`;
      }).join('');
      result.push(`<g data-vertical-block="${first.writing_mode}" data-paragraph-id="${xml(first.paragraph_id)}" aria-label="${xml(group.map(l=>l.text).join('\n')).replaceAll('\n','&#10;')}">${columns}</g>`);
    }else group.forEach((line,j)=>result.push(textLineSVG(line,ids[i+j])));
    i=end;
  }
  return result.join('');
}

export function textSVG(text,width,height,idPrefix='text'){
  const ids=text.lines.map((line,index)=>({...(line.text_shadow?.length?{shadow:`${idPrefix}-l${index}-shadow`}:{}),...(line.fill_gradient&&!line.glyph_layout?{fill:`${idPrefix}-l${index}-fill`}:{})}));
  const patterns=new Map();
  for(const [index,line] of text.lines.entries()){
    ids[index].patterns=new Map();
    ids[index].local=new Map();
    ids[index].outlines=new Map();
    ids[index].filters=new Map();
    const parts=line.glyph_layout??line.style_runs??[];
    for(const [i,part] of parts.entries()){
      const span=line.glyph_layout?line.style_runs[part.span_index]:part;
      if(span.emoji)continue;
      function add(g,points,offset,map,id){
        if(!g||(!points&&!offset))return;
        const coords=points??gradientPoints(g,[line.x+offset[0],line.baseline+offset[1],line.x+offset[2],line.baseline+offset[3]]);
        map.set(i,id);
        patterns.set(id,gradientDefinition(id,g,coords));
      }
      const id=idPrefix+'-l'+index;
      add(span.span_gradient===null?null:(span.span_gradient??line.fill_gradient),part.gradient_points,part.gradient_offset,ids[index].local,id+'-g'+i);
      add(span.stroke?.gradient,part.stroke_gradient_points,part.stroke_gradient_offset,ids[index].outlines,id+'-s'+i);
    }
    for(const [i,part] of parts.entries()){
      const span=line.glyph_layout?line.style_runs[part.span_index]:part;
      if(!span.text_shadow?.length||span.emoji)continue;
      // 片段自己的阴影/发光：每个片段一个滤镜，导出为该文字片段的原生效果。
      const id=idPrefix+'-l'+index+'-f'+i;
      ids[index].filters.set(i,id);
      patterns.set(id,lightFilter(id,span.text_shadow,width,height));
    }
    for(const [i,part] of parts.entries()){
      const span=line.glyph_layout?line.style_runs[part.span_index]:part;
      if(!span.pattern_asset||span.emoji)continue;
      const asset=span.pattern_asset,id=idPrefix+'-l'+index+'-p'+i;
      ids[index].patterns.set(i,id);
      const transform=multiply(line.transform??[1,0,0,1,0,0],line.glyph_layout?(part.transform??[1,0,0,1,0,0]):[1,0,0,1,0,0]);
      patterns.set(id,patternDefinition(id,asset,{pageOrigin:text.page_origin??asset.page_origin,transform}));
    }
  }
  const defs=[...patterns.values()].join('')+text.lines.map((line,index)=>lineDefinitions(line,ids[index],width,height)).join('');
  return `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}" viewBox="0 0 ${width} ${height}" overflow="hidden"><style></style>${defs?`<defs>${defs}</defs>`:''}${textBlockMarkup(text.lines,ids)}</svg>`;
}
