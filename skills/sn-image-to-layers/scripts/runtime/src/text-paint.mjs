import {liteAdaptor} from 'mathjax-full/js/adaptors/liteAdaptor.js';
import 'mathjax-full/js/util/entities/all.js';
import {selectionStyles,selectionPaint,validateSelectionMap} from './text-selection.mjs';
import {lineEffects,runEffects} from './text-effects.mjs';
import {patternDefinition} from './material-fill.mjs';

const adaptor=liteAdaptor();
const xml=value=>String(value).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&apos;'}[c]));
const drawable=new Set(['path','rect','circle','ellipse','polygon','polyline','line','text','image','use']);
const opening=node=>'<'+adaptor.kind(node)+adaptor.allAttributes(node).map(({name,value})=>' '+name+'="'+xml(value)+'"').join('')+'>';
const identity=[1,0,0,1,0,0];
const multiply=(a,b)=>[a[0]*b[0]+a[2]*b[1],a[1]*b[0]+a[3]*b[1],a[0]*b[2]+a[2]*b[3],a[1]*b[2]+a[3]*b[3],a[0]*b[4]+a[2]*b[5]+a[4],a[1]*b[4]+a[3]*b[5]+a[5]];
function transform(value=''){
  let matrix=identity;
  for(const [,name,args] of value.matchAll(/([A-Za-z]+)\(([^)]*)\)/g)){
    const v=args.trim().split(/[\s,]+/).map(Number),r=(v[0]??0)*Math.PI/180;
    let next;
    if(name==='matrix')next=v;
    else if(name==='translate')next=[1,0,0,1,v[0],v[1]??0];
    else if(name==='scale')next=[v[0],0,0,v[1]??v[0],0,0];
    else if(name==='rotate'){
      next=[Math.cos(r),Math.sin(r),-Math.sin(r),Math.cos(r),0,0];
      if(v.length===3)next=multiply(multiply([1,0,0,1,v[1],v[2]],next),[1,0,0,1,-v[1],-v[2]]);
    }else if(name==='skewX')next=[1,0,Math.tan(r),1,0,0];
    else if(name==='skewY')next=[1,Math.tan(r),0,1,0,0];
    else throw Error('unsupported_layout_transform: '+name);
    matrix=multiply(matrix,next);
  }
  return matrix;
}
function transformedBounds(box,m){
  const points=[[box[0],box[1]],[box[2],box[1]],[box[0],box[3]],[box[2],box[3]]].map(([x,y])=>[m[0]*x+m[2]*y+m[4],m[1]*x+m[3]*y+m[5]]);
  return [Math.min(...points.map(p=>p[0])),Math.min(...points.map(p=>p[1])),Math.max(...points.map(p=>p[0])),Math.max(...points.map(p=>p[1]))];
}
const wrap=(unit,leaf)=>unit.ancestors.join('')+leaf+unit.ancestors.map(s=>'</'+s.slice(1).split(/[\s>]/)[0]+'>').reverse().join('');

// 内容适配器提供带源范围的 SVG 单元；公共层只认识绘制单元，不识别内容类型。
export function svgPrimitives(markup) {
  const document=adaptor.parse('<svg xmlns="http://www.w3.org/2000/svg">'+markup+'</svg>','text/html');
  const root=adaptor.firstChild(adaptor.body(document)),units=[];
  const walk=(node,ancestors,source={},matrix=identity,bounds)=>{
    const kind=adaptor.kind(node);
    if(kind==='#text'||kind==='#comment')return;
    matrix=multiply(matrix,transform(adaptor.getAttribute(node,'transform')));
    const local=adaptor.getAttribute(node,'data-layout-bounds');
    if(local!==undefined)bounds=transformedBounds(local.split(' ').map(Number),matrix);
    const start=adaptor.getAttribute(node,'data-source-start');
    if(start!==undefined)source={start:Number(start),end:Number(adaptor.getAttribute(node,'data-source-end')),
      token:adaptor.getAttribute(node,'data-source-token')==='true'};
    if(drawable.has(kind)){
      units.push({...source,tag:kind,leaf:adaptor.outerHTML(node),ancestors,...(bounds?{bounds}:{})});
      return;
    }
    for(const child of adaptor.childNodes(node))walk(child,node===root?ancestors:[...ancestors,opening(node)],source,matrix,bounds);
  };
  walk(root,[]);
  return units;
}

function primitive(unit,paint,fill) {
  const document=adaptor.parse('<svg>'+unit.leaf+'</svg>','text/html');
  const node=adaptor.firstChild(adaptor.firstChild(adaptor.body(document)));
  const set=(name,value)=>adaptor.setAttribute(node,name,String(value));
  if(paint.color!==undefined||fill)set('fill',fill??paint.color);
  if(paint.fill_opacity!==undefined)set(unit.tag==='image'?'opacity':'fill-opacity',paint.fill_opacity);
  if(paint.stroke){
    set('stroke',paint.stroke.color);set('stroke-width',paint.stroke.width_px);
    set('stroke-opacity',paint.stroke.opacity??1);set('stroke-linejoin','round');
    set('vector-effect','non-scaling-stroke');
    set('paint-order',paint.stroke.paint_order==='stroke_above'?'fill stroke':'stroke fill');
  }else if(paint.stroke===null)set('stroke','none');
  return wrap(unit,adaptor.outerHTML(node));
}

export function paintFragment(fragment,line,id='paint') {
  const selections=selectionStyles(line),units=fragment.units??svgPrimitives(fragment.markup);
  validateSelectionMap(selections,units);
  if(selections.length&&units.some(u=>u.start==null))throw Error('invalid_text_selection: content adapter has unmapped drawable units');
  const bounds=fragment.bounds,defs=[],bodies=[],shadows=new Map();
  const base={...runEffects(line),...lineEffects(line),...(line.pattern_asset?{pattern_asset:line.pattern_asset}:{})};
  const patches=[...selections].sort((a,b)=>(b.end-b.start)-(a.end-a.start));
  const gradients=new Map();
  const gradientFill=(g,frame=bounds)=>{
    const key=JSON.stringify([g,frame]);
    if(!gradients.has(key)){
      const name=id+'-gradient-'+gradients.size;
      const point=p=>[frame[0]+p[0]*(frame[2]-frame[0]),frame[1]+p[1]*(frame[3]-frame[1])];
      const stops=g.stops.map(s=>'<stop offset="'+s.offset+'" stop-color="'+s.color+'" stop-opacity="'+(s.opacity??1)+'"/>').join('');
      if(g.type==='radial'){
        const [cx,cy]=point(g.center),r=g.radius*Math.min(frame[2]-frame[0],frame[3]-frame[1]);
        defs.push(`<radialGradient id="${name}" gradientUnits="userSpaceOnUse" cx="${cx}" cy="${cy}" r="${r}">${stops}</radialGradient>`);
      }else{
        const [x1,y1]=point(g.start),[x2,y2]=point(g.end);
        defs.push(`<linearGradient id="${name}" gradientUnits="userSpaceOnUse" x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}">${stops}</linearGradient>`);
      }
      gradients.set(key,name);
    }
    return 'url(#'+gradients.get(key)+')';
  };
  const masked=(unit,paint,fill,name,pad=0)=>{
    const x=bounds[0]-pad,y=bounds[1]-pad,w=bounds[2]-bounds[0]+2*pad,h=bounds[3]-bounds[1]+2*pad;
    defs.push(`<mask id="${name}" maskUnits="userSpaceOnUse" x="${x}" y="${y}" width="${w}" height="${h}" style="mask-type:alpha">${primitive(unit,paint)}</mask>`);
    return `<rect x="${x}" y="${y}" width="${w}" height="${h}" fill="${fill}" mask="url(#${name})"/>`;
  };
  let extent=[...bounds];
  for(const unit of units){
    const paint={...base,...unit.base_paint};
    let paintBounds=unit.bounds??bounds,fillBounds=unit.span_gradient?unit.paint_bounds:bounds,strokeBounds=unit.local_stroke_gradient?unit.paint_bounds:bounds;
    for(const selection of patches)if(unit.start>=selection.start&&unit.end<=selection.end){
      Object.assign(paint,selectionPaint(paint,selection.paint,line.selection_assets?.[selection.id]));
      if(Object.hasOwn(selection.paint,'fill_gradient'))fillBounds=bounds;
      if(Object.hasOwn(selection.paint,'stroke'))strokeBounds=bounds;
    }
    if(paint.text_decoration?.length&&!unit.decorations)throw Error('unsupported_selection_paint: text_decoration requires decoration metrics');
    if(paint.text_decoration?.length&&(paint.fill_gradient||paint.stroke))throw Error('unsupported_text_effect_combination: text_decoration with stroke or fill_gradient');
    if(unit.tag==='image'&&(paint.color||paint.fill_gradient||paint.stroke))throw Error('unsupported_selection_paint: image fill or stroke');
    let fill;
    if(paint.fill_gradient)fill=gradientFill(paint.fill_gradient,fillBounds);
    else if(paint.pattern_asset){
      const name=id+'-pattern-'+bodies.length;
      defs.push(patternDefinition(name,paint.pattern_asset,{pageOrigin:line.page_origin??paint.pattern_asset.page_origin}));
      fill='url(#'+name+')';
    }
    let body=fill?masked(unit,{color:'#FFFFFF',stroke:null,fill_opacity:paint.fill_opacity??1},fill,id+'-mask-'+bodies.length):primitive(unit,{...paint,stroke:null});
    if(paint.stroke){
      const stroke=paint.stroke.gradient?
        masked(unit,{color:'#000000',fill_opacity:0,stroke:{...paint.stroke,color:'#FFFFFF'}},gradientFill(paint.stroke.gradient,strokeBounds),id+'-stroke-mask-'+bodies.length,paint.stroke.width_px):
        primitive(unit,{...paint,color:'#000000',fill_opacity:0});
      body=paint.stroke.paint_order==='stroke_above'?body+stroke:stroke+body;
    }
    for(const decoration of paint.text_decoration??[]){
      let metric=unit.decorations[decoration];
      if(unit.decoration_geometry&&(paint.text_decoration_thickness_px!==undefined||paint.text_decoration_offset_px!==undefined)){
        const {matrix:m,x,end_x,baseline}=unit.decoration_geometry;
        const points=metric.path.match(/[-+]?(?:\d*\.)?\d+(?:e[-+]?\d+)?/gi).map(Number);
        const scale=Math.hypot(m[2],m[3]);
        const thickness=paint.text_decoration_thickness_px??Math.hypot(points[6]-points[0],points[7]-points[1])/scale;
        const determinant=m[0]*m[3]-m[1]*m[2];
        const cy=(m[0]*((points[1]+points[7])/2-m[5])-m[1]*((points[0]+points[6])/2-m[4]))/determinant;
        const center=paint.text_decoration_offset_px===undefined?cy:baseline+paint.text_decoration_offset_px;
        const mapped=[[x,center-thickness/2],[end_x,center-thickness/2],[end_x,center+thickness/2],[x,center+thickness/2]].map(([a,b])=>[m[0]*a+m[2]*b+m[4],m[1]*a+m[3]*b+m[5]]);
        metric={path:'M'+mapped.map(p=>p.join(' ')).join(' L')+' Z',bounds:[Math.min(...mapped.map(p=>p[0])),Math.min(...mapped.map(p=>p[1])),Math.max(...mapped.map(p=>p[0])),Math.max(...mapped.map(p=>p[1]))].map((v,i)=>v+(unit.decoration_offset?.[i%2]??0))};
      }
      if(unit.decoration_bounds_matrix&&unit.decoration_geometry&&(paint.text_decoration_thickness_px!==undefined||paint.text_decoration_offset_px!==undefined))metric={...metric,bounds:transformedBounds(metric.bounds,unit.decoration_bounds_matrix)};
      const color=paint.text_decoration_color??paint.color??unit.color??line.color??'#000000';
      body+=wrap(unit,'<path d="'+xml(metric.path)+'" fill="'+xml(color)+'" fill-opacity="'+(paint.fill_opacity??1)+'"/>');
      extent=[Math.min(extent[0],metric.bounds[0]),Math.min(extent[1],metric.bounds[1]),Math.max(extent[2],metric.bounds[2]),Math.max(extent[3],metric.bounds[3])];
      paintBounds=[Math.min(paintBounds[0],metric.bounds[0]),Math.min(paintBounds[1],metric.bounds[1]),Math.max(paintBounds[2],metric.bounds[2]),Math.max(paintBounds[3],metric.bounds[3])];
    }
    bodies.push(body);
    const radius=(paint.stroke?.width_px??0)/2;
    if(radius)extent=[Math.min(extent[0],paintBounds[0]-radius),Math.min(extent[1],paintBounds[1]-radius),Math.max(extent[2],paintBounds[2]+radius),Math.max(extent[3],paintBounds[3]+radius)];
    if(paint.text_shadow?.length){
      const key=JSON.stringify(paint.text_shadow);
      if(!shadows.has(key))shadows.set(key,[]);
      shadows.get(key).push(body);
      for(const s of paint.text_shadow){
        const pad=s.blur_px*1.5+(s.spread_px??0)+radius+2;
        extent=[Math.min(extent[0],paintBounds[0]+s.offset_x_px-pad),Math.min(extent[1],paintBounds[1]+s.offset_y_px-pad),
          Math.max(extent[2],paintBounds[2]+s.offset_x_px+pad),Math.max(extent[3],paintBounds[3]+s.offset_y_px+pad)];
      }
    }
  }
  const background=[];
  for(const [key,parts] of shadows){
    for(const s of JSON.parse(key).reverse()){
    const name=id+'-shadow-'+background.length;
    defs.push('<filter id="'+name+'" filterUnits="userSpaceOnUse" x="'+extent[0]+'" y="'+extent[1]+'" width="'+(extent[2]-extent[0])+'" height="'+(extent[3]-extent[1])+'" color-interpolation-filters="sRGB">'+
      (s.spread_px?'<feMorphology in="SourceAlpha" operator="dilate" radius="'+s.spread_px+'" result="spread"/>':'')+
      '<feGaussianBlur in="'+(s.spread_px?'spread':'SourceAlpha')+'" stdDeviation="'+s.blur_px/2+'"/><feOffset result="offset" dx="'+s.offset_x_px+'" dy="'+s.offset_y_px+'"/><feFlood flood-color="'+s.color+'" flood-opacity="'+s.opacity+'"/><feComposite in2="offset" operator="in"/></filter>');
    background.push('<g filter="url(#'+name+')">'+parts.join('')+'</g>');
    }
  }
  return {markup:(defs.length?'<defs>'+defs.join('')+'</defs>':'')+'<g opacity="'+(line.opacity??1)+'">'+background.join('')+bodies.join('')+'</g>',
    bounds:extent,source_map:units.map(({start,end,token,bounds})=>({start,end,token,bounds})),selection_styles:selections};
}
