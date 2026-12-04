// Shared contract for model proposals, revisions and the local SVG compiler.
// Only finite numbers and enumerated/validated strings reach SVG attributes.
import {createHash} from 'node:crypto';
import {normalizePattern,patternDefinition} from './material-fill.mjs';
import {gradient,shadows,lightFilter} from './text-effects.mjs';
export const GEOMETRY_SPEC_VERSION = 3;
export const GEOMETRY_TYPES = Object.freeze({
  line: {fields: ['x1', 'y1', 'x2', 'y2'], description: '直线：中心线起终点 x1,y1,x2,y2'},
  polyline: {fields: ['points'], description: '开放折线：有序 points=[[x,y],...]，至少2点，不自动闭合'},
  rect: {fields: ['x', 'y', 'width', 'height', 'rx', 'ry'], description: '矩形：左上 x,y 与 width,height；可选圆角 rx,ry，省略均为0，只写一个时另一个取同值'},
  circle: {fields: ['cx', 'cy', 'r'], description: '圆：中心 cx,cy 与半径 r'},
  ellipse: {fields: ['cx', 'cy', 'rx', 'ry'], description: '椭圆：中心 cx,cy 与水平/垂直半径 rx,ry'},
  polygon: {fields: ['points'], description: '闭合多边形：有序 points，至少3个不同点，自动连接末点与首点'},
  arc: {fields: ['cx', 'cy', 'rx', 'ry', 'start_angle_deg', 'sweep_angle_deg', 'closure'], description: '椭圆弧：cx,cy,rx,ry,start_angle_deg,sweep_angle_deg；0°在右方，90°在下方，正扫角顺时针，负扫角逆时针，0<绝对扫角≤360；closure=open(默认)/chord(直线连两端)/sector(两端连圆心)'},
  quadratic_bezier: {fields: ['start', 'control', 'end', 'closed'], description: '二次曲线：start,control,end 均为[x,y]；控制点规定弯曲方向，不是曲线上必经点；closed默认false，为true时直线封口'},
  cubic_bezier: {fields: ['start', 'control1', 'control2', 'end', 'closed'], description: '三次曲线：start,control1,control2,end 均为[x,y]；两控制点分别控制起终点切向；closed默认false'},
});
const common = ['fill_pattern','fill_gradient','stroke_gradient','outer_glow','fill', 'stroke', 'stroke_width', 'opacity', 'fill_opacity', 'stroke_opacity',
  'stroke_linecap', 'stroke_linejoin', 'stroke_miterlimit', 'stroke_dasharray', 'stroke_dashoffset', 'fill_rule', 'rotation'];

function object(value, allowed, name) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw Error(`${name} must be an object`);
  for (const key of Object.keys(value)) if (!allowed.includes(key)) throw Error(`Unsupported ${name} property: ${key}`);
}
function fieldError(field, value, reason, message) {
  const actualType=value===null?'null':Array.isArray(value)?'array':typeof value;
  const serialized=JSON.stringify(value)??String(value),valuePreview=serialized.slice(0,240);
  const diagnostic={field,actualType,valuePreview,truncated:serialized.length>240,
    ...(Array.isArray(value)||typeof value==='string'?{length:value.length}:{}),reason};
  return Object.assign(Error(message??`${field}: ${reason}; received ${actualType} ${valuePreview}${diagnostic.truncated?'…':''}`),{diagnostics:[diagnostic]});
}
function num(value, name, min, max, positive = false) {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < min || value > max || (positive && value === 0)) {
    const expected='expected a finite number'+(Number.isFinite(min)?` ${positive ? '>' : '>='} ${min}`:'')
      +(Number.isFinite(max)?` and <= ${max}`:'');
    throw fieldError(name,value,expected,
      `Invalid geometry ${name}: received ${(JSON.stringify(value)??String(value)).slice(0,240)}; ${expected}`);
  }
  return value;
}
function choice(value, values, name) {
  if (!values.includes(value)) throw Error(`Invalid geometry ${name}; expected ${values.join('|')}`);
  return value;
}
function bool(value, name) {
  if (typeof value !== 'boolean') throw Error(`Invalid geometry ${name}; expected boolean`);
  return value;
}
function color(value, name) {
  if (value !== 'none' && (typeof value !== 'string' || !/^#[0-9a-f]{6}$/i.test(value)))
    throw Error(`Invalid geometry ${name}; expected #RRGGBB or none`);
  return value;
}
const format = n => String(Number(n.toFixed(10)));

const normalizeAngle = angle => angle % 360 || 0;
const strokeWidthFor = (p,{width,height}) => !p.stroke_gradient && (p.stroke ?? 'none') === 'none' ? 1
  : num(p.stroke_width ?? 1,'stroke_width',0,Math.min(512,Math.max(width,height)),true);

function geometryViewport({width,height},{planning=false,clip=false}={}) {
  if (![width,height].every(n=>Number.isSafeInteger(n)&&n>0)
    || (!planning&&(width>8192||height>8192||width*height>32_000_000)))
    throw Error('Invalid or excessive reconstruction dimensions');
  const x=(v,name)=>num(v,name,clip?-width:0,clip?2*width:width);
  const y=(v,name)=>num(v,name,clip?-height:0,clip?2*height:height);
  const point=(p,name)=>{
    if(!Array.isArray(p)||p.length!==2)throw fieldError(name,p,'expected [x,y], an array of exactly two finite numbers');
    return [x(p[0],name+'[0]'),y(p[1],name+'[1]')];
  };
  return {width,height,clip,x,y,point};
}

function geometryElement(p,viewport,points) {
  const {x,y,point,clip,width,height}=viewport;
  let attributes, tag, open = false;
  if (p.type === 'line') {
    const x1 = x(p.x1, 'x1'), y1 = y(p.y1, 'y1'), x2 = x(p.x2, 'x2'), y2 = y(p.y2, 'y2');
    if (x1 === x2 && y1 === y2 && (p.stroke_linecap ?? 'butt') !== 'round') throw Error('Line geometry must have nonzero length');
    tag = 'line'; open = true; attributes = `x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}"`;
  } else if (p.type === 'polyline' || p.type === 'polygon') {
    tag = p.type; open = tag === 'polyline'; attributes = `points="${(points ?? p.points.map((v,i)=>point(v,`points[${i}]`))).map(v => v.join(',')).join(' ')}"`;
  } else if (p.type === 'rect') {
    const px = x(p.x, 'x'), py = y(p.y, 'y');
    const w = num(p.width, 'width', 0, clip ? 2 * width : width - px, true);
    const h = num(p.height, 'height', 0, clip ? 2 * height : height - py, true);
    const rx = Math.min(num(p.rx ?? p.ry ?? 0, 'rx', 0, Infinity),w/2);
    const ry = Math.min(num(p.ry ?? p.rx ?? 0, 'ry', 0, Infinity),h/2);
    tag = 'rect'; attributes = `x="${px}" y="${py}" width="${w}" height="${h}" rx="${rx}" ry="${ry}"`;
  } else if (['circle', 'ellipse', 'arc'].includes(p.type)) {
    const cx = x(p.cx, 'cx'), cy = y(p.cy, 'cy');
    const rx = num(p.type === 'circle' ? p.r : p.rx, 'rx/r', 0, clip ? 2 * width : Math.min(cx, width - cx), true);
    const ry = num(p.type === 'circle' ? p.r : p.ry, 'ry/r', 0, clip ? 2 * height : Math.min(cy, height - cy), true);
    if (p.type === 'arc') {
      const start = normalizeAngle(num(p.start_angle_deg, 'start_angle_deg', -Infinity, Infinity));
      const sweep = num(p.sweep_angle_deg, 'sweep_angle_deg', -360, 360, true);
      const closure = choice(p.closure ?? 'open', ['open', 'chord', 'sector'], 'closure');
      const at = a => [format(cx + rx * Math.cos(a * Math.PI / 180)), format(cy + ry * Math.sin(a * Math.PI / 180))].join(' ');
      // Two <=180 degree arcs also represent a full ellipse without equal-endpoint ambiguity.
      const parts = Math.ceil(Math.abs(sweep) / 180), step = sweep / parts;
      let d = `M ${at(start)}`;
      for (let i = 1; i <= parts; i++) d += ` A ${rx} ${ry} 0 0 ${sweep > 0 ? 1 : 0} ${at(start + step * i)}`;
      if (closure === 'sector') d += ` L ${cx} ${cy}`;
      if (closure !== 'open') d += ' Z';
      tag = 'path'; open = closure === 'open'; attributes = `d="${d}"`;
    } else {
      tag = p.type; attributes = `cx="${cx}" cy="${cy}" ` + (tag === 'circle' ? `r="${rx}"` : `rx="${rx}" ry="${ry}"`);
    }
  } else {
    const start = point(p.start, 'start'), end = point(p.end, 'end');
    const controls = p.type === 'quadratic_bezier' ? [point(p.control, 'control')]
      : [point(p.control1, 'control1'), point(p.control2, 'control2')];
    if ([...controls, end].every(v => v[0] === start[0] && v[1] === start[1])) throw Error('Bezier geometry must have nonzero extent');
    const closed = bool(p.closed ?? false, 'closed');
    tag = 'path'; open = !closed;
    attributes = `d="M ${start.join(' ')} ${p.type === 'quadratic_bezier' ? 'Q' : 'C'} ${controls.map(v => v.join(' ')).join(' ')} ${end.join(' ')}${closed ? ' Z' : ''}"`;
  }
  return {tag,attributes,open};
}

function mapGeometryPrimitives(primitives,transform) {
  const errors=[];
  const results=primitives.map((p,index)=>{
    try {return transform(p);}
    catch(error) {
      for(const issue of error.errors??[error])errors.push(Object.assign(
        Error(`primitives[${index}] (${p?.type??'missing type'}): ${issue.message}`,{cause:issue}),
        {diagnostics:issue.diagnostics?.map(d=>({...d,field:`primitives[${index}].${d.field}`,primitiveIndex:index,primitiveType:p?.type}))}));
    }
  });
  if(errors.length)throw Object.assign(new AggregateError(errors,errors.map(e=>e.message).join('\n')),
    {diagnostics:errors.flatMap(e=>e.diagnostics??[])});
  return results;
}

/** Check only the changed coordinate frame and raster budget, after the full
 * source geometry contract has passed. Styles and schema do not change when
 * translating a validated plan into its execution window. */
export function validateGeometryViewport(spec,size) {
  const viewport=geometryViewport(size,{clip:spec.clip_to_viewport??false});
  mapGeometryPrimitives(spec.primitives,p=>{
    geometryElement(p,viewport);
    strokeWidthFor(p,size);
    if(p.rotation) {
      viewport.x(p.rotation.cx,'rotation.cx');
      viewport.y(p.rotation.cy,'rotation.cy');
    }
  });
}

/** Compile bounded structured data; model-provided SVG/path/CSS is never used. */
export function compileGeometrySVG(spec, {width, height}, assets) {
  if(!assets && spec?.primitives?.some(p=>p.fill_pattern))throw Error('Geometry texture assets must be prepared before rendering');
  return compileGeometry(spec,{width,height},{assets});
}

export function validateGeometrySpec(spec,size){
  compileGeometry(spec,size);
}

function compileGeometry(spec,{width,height},{planning=false,assets}={}) {
  object(spec, ['primitives', 'clip_to_viewport'], 'geometry spec');
  const clip = bool(spec.clip_to_viewport ?? false, 'clip_to_viewport');
  if (!Array.isArray(spec.primitives) || !spec.primitives.length)
    throw Error('Geometry must contain at least one primitive');
  const viewport=geometryViewport({width,height},{planning,clip});
  const {x,y,point}=viewport;
  const defs=new Map();
  const elements = mapGeometryPrimitives(spec.primitives,p => {
    const definition = GEOMETRY_TYPES[p?.type];
    if (!definition || !Object.hasOwn(GEOMETRY_TYPES, p.type)) throw Error('Unsupported geometry primitive type');
    object(p, ['type', ...definition.fields, ...common], 'primitive');
    let dash = p.stroke_dasharray ?? [];
    const minimum=p.type==='polygon'?3:2;
    let points;
    const sequenceErrors=[];
    const check=fn=>{try{fn();}catch(error){sequenceErrors.push(error);}};
    // 点集与虚线独立检查；失败后不再执行依赖它们的绘制计算。
    check(()=>{
      if(!Array.isArray(dash))throw fieldError('stroke_dasharray',dash,'expected an array of dash/gap lengths');
      dash.forEach((n,i)=>check(()=>num(n,`stroke_dasharray[${i}]`,0,Infinity)));
      if(dash.length&&dash.every(n=>n===0))throw fieldError('stroke_dasharray',dash,'expected positive total length');
    });
    if(p.type==='polyline'||p.type==='polygon')check(()=>{
      if(!Array.isArray(p.points))throw fieldError('points',p.points,'expected a two-dimensional numeric array [[x,y],...]');
      if(p.points.length<minimum)throw fieldError('points',p.points,`received ${p.points.length} points; ${p.type} requires at least ${minimum}`);
      points=p.points.map((v,i)=>{let result;check(()=>{result=point(v,`points[${i}]`);});return result;});
      if(points.every(Boolean)&&new Set(points.map(v=>v.join(','))).size<minimum)
        throw fieldError('points',p.points,`${p.type} requires at least ${minimum} distinct points`);
    });
    if(sequenceErrors.length)throw new AggregateError(sequenceErrors,'Invalid geometry sequence fields');
    if(dash.length%2)dash=[...dash,...dash];
    const opacity = num(p.opacity ?? 1, 'opacity', 0, 1);
    let fill = color(p.fill ?? 'none', 'fill');
    let stroke=color(p.stroke ?? 'none','stroke');
    const key=value=>'geom-'+createHash('sha256').update(JSON.stringify(value)).digest('hex');
    function gradientPaint(value,outline){
      const g=gradient(value),radial=g.type==='radial',tag=radial?'radialGradient':'linearGradient';
      let coords=radial?`cx="${g.center[0]}" cy="${g.center[1]}" r="${g.radius}"`:
        `x1="${g.start[0]}" y1="${g.start[1]}" x2="${g.end[0]}" y2="${g.end[1]}"`;
      if(outline){
        // 水平和垂直线的几何边界有一维为零，改用有面积的描边坐标框。
        const [l,t,r,b]=primitiveBounds(p),w=strokeWidthFor(p,{width,height});
        if(l===r||t===b)coords+=` gradientUnits="userSpaceOnUse" gradientTransform="translate(${l===r?l-w/2:l} ${t===b?t-w/2:t}) scale(${r-l||w} ${b-t||w})"`;
      }
      const id=key([coords,g.stops]);
      const stops=g.stops.map(s=>`<stop offset="${s.offset}" stop-color="${s.color}" stop-opacity="${s.opacity}"/>`).join('');
      defs.set(id,`<${tag} id="${id}" ${coords}>${stops}</${tag}>`);
      return 'url(#'+id+')';
    }
    if(p.fill_pattern && p.fill_gradient)throw Error('Choose one geometry fill');
    if(p.fill_gradient)fill=gradientPaint(p.fill_gradient,false);
    if(p.stroke_gradient)stroke=gradientPaint(p.stroke_gradient,true);
    if(p.fill_pattern){
      const pattern=normalizePattern(p.fill_pattern),id=key([pattern,p.rotation]);
      fill='url(#'+id+')';
      if(assets){
        let transform;
        if(p.rotation){const a=p.rotation.angle_deg*Math.PI/180,c=Math.cos(a),s=Math.sin(a),cx=p.rotation.cx,cy=p.rotation.cy;transform=[c,s,-s,c,cx-c*cx+s*cy,cy-s*cx-c*cy];}
        defs.set(id,patternDefinition(id,assets.get(p),{transform}));
      }
    }
    let filter='';
    const lights=shadows(p.outer_glow);
    if(lights){
      if(lights.some(s=>s.offset_x_px||s.offset_y_px||s.blur_px>512))throw Error('outer_glow requires zero offsets and blur_px <= 512');
      const id=key(lights);
      defs.set(id,lightFilter(id,lights,width,height));
      filter=` filter="url(#${id})"`;
    }
    const strokeWidth = strokeWidthFor(p,{width,height});
    const cap = choice(p.stroke_linecap ?? 'butt', ['butt', 'round', 'square'], 'stroke_linecap');
    const join = choice(p.stroke_linejoin ?? 'miter', ['miter', 'round', 'bevel'], 'stroke_linejoin');
    const miter = num(p.stroke_miterlimit ?? 4, 'stroke_miterlimit', 1, 100);
    const fillRule = choice(p.fill_rule ?? 'nonzero', ['nonzero', 'evenodd'], 'fill_rule');
    const fillOpacity = num(p.fill_opacity ?? 1, 'fill_opacity', 0, 1);
    const strokeOpacity = num(p.stroke_opacity ?? 1, 'stroke_opacity', 0, 1);
    const dashOffset = dash.length ? num(p.stroke_dashoffset ?? 0, 'stroke_dashoffset', -Infinity, Infinity) : 0;
    let transform = '';
    if (p.rotation !== undefined) {
      object(p.rotation, ['angle_deg', 'cx', 'cy'], 'rotation');
      const angle = normalizeAngle(num(p.rotation.angle_deg, 'rotation.angle_deg', -Infinity, Infinity));
      transform = ` transform="rotate(${angle} ${x(p.rotation.cx, 'rotation.cx')} ${y(p.rotation.cy, 'rotation.cy')})"`;
    }
    const style = `fill="${fill}" stroke="${stroke}" stroke-width="${strokeWidth}" opacity="${opacity}" fill-opacity="${fillOpacity}" stroke-opacity="${strokeOpacity}" stroke-linecap="${cap}" stroke-linejoin="${join}" stroke-miterlimit="${miter}" fill-rule="${fillRule}"${dash.length ? ` stroke-dasharray="${dash.join(' ')}" stroke-dashoffset="${dashOffset}"` : ''}${transform}`;
    const {tag,attributes,open}=geometryElement(p,viewport,points);
    if (open && fill !== 'none') throw Error('Open geometry must have fill=none; explicitly close the shape to fill it');
    if (open && stroke === 'none') throw Error('Open geometry requires a stroke color');
    if (fill === 'none' && stroke === 'none') throw Error('Geometry primitive must have fill or stroke');
    const element=`<${tag} ${attributes} ${style}/>`;
    return filter?`<g${filter}>${element}</g>`:element;
  });
  return `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}" viewBox="0 0 ${width} ${height}" overflow="hidden">${defs.size?'<defs>'+[...defs.values()].join('')+'</defs>':''}${elements.join('')}</svg>`;
}

const pointBounds=points=>[Math.min(...points.map(p=>p[0])),Math.min(...points.map(p=>p[1])),Math.max(...points.map(p=>p[0])),Math.max(...points.map(p=>p[1]))];
function primitiveBounds(p){
  let bounds;
  if(p.type==='line')bounds=pointBounds([[p.x1,p.y1],[p.x2,p.y2]]);
  else if(p.type==='polyline'||p.type==='polygon')bounds=pointBounds(p.points);
  else if(p.type==='rect')bounds=[p.x,p.y,p.x+p.width,p.y+p.height];
  else if(['circle','ellipse','arc'].includes(p.type)){
    const rx=p.type==='circle'?p.r:p.rx,ry=p.type==='circle'?p.r:p.ry;
    bounds=[p.cx-rx,p.cy-ry,p.cx+rx,p.cy+ry];
  }else bounds=pointBounds([p.start,...(p.type==='quadratic_bezier'?[p.control]:[p.control1,p.control2]),p.end]);
  return bounds;
}

/** Conservative execution bounds in original pixels, including transformed
 * paint and the untransformed control geometry needed by the SVG compiler.
 * Arc ellipses, curve control hulls and miter limits may leave extra padding;
 * no inferred shape or appearance is added. The source canvas remains finite.
 */
export function geometryPlanningBounds(spec,canvas) {
  // Validate against the source, not the model's independently estimated box.
  // No image is allocated here; raster limits are checked on the final crop.
  compileGeometry(spec,canvas,{planning:true});
  const union=(a,b)=>[Math.min(a[0],b[0]),Math.min(a[1],b[1]),Math.max(a[2],b[2]),Math.max(a[3],b[3])];
  let total=[Infinity,Infinity,-Infinity,-Infinity];
  for(const p of spec.primitives) {
    const bounds=primitiveBounds(p);
    const hasStroke=p.stroke_gradient||(p.stroke&&p.stroke!=='none');
    let padding=hasStroke?(p.stroke_width??1)/2:0;
    if(!['circle','ellipse','rect'].includes(p.type)){
      const hasJoins=['polyline','polygon'].includes(p.type)||p.closed||p.type==='arc'&&p.closure&&p.closure!=='open';
      const joinFactor=hasJoins&&(p.stroke_linejoin??'miter')==='miter'?(p.stroke_miterlimit??4):1;
      padding*=Math.max(joinFactor,p.stroke_linecap==='square'?Math.SQRT2:1);
    }
    const paint=[bounds[0]-padding,bounds[1]-padding,bounds[2]+padding,bounds[3]+padding];
    let required=paint;
    if(p.rotation){
      const {cx,cy}=p.rotation,rad=normalizeAngle(p.rotation.angle_deg)*Math.PI/180,c=Math.cos(rad),s=Math.sin(rad);
      const points=[[paint[0],paint[1]],[paint[2],paint[1]],[paint[2],paint[3]],[paint[0],paint[3]]]
        .map(([x,y])=>[cx+(x-cx)*c-(y-cy)*s,cy+(x-cx)*s+(y-cy)*c]);
      required=union(union(bounds,[cx,cy,cx,cy]),pointBounds(points));
    }
    const reach=Math.max(0,...(p.outer_glow??[]).map(s=>Math.ceil(2*(s.blur_px??0))));
    total=union(total,[required[0]-reach,required[1]-reach,required[2]+reach,required[3]+reach]);
  }
  // SVG output represents the source canvas, never imaginary pixels beyond it.
  const result=[Math.max(0,Math.floor(total[0])),Math.max(0,Math.floor(total[1])),
    Math.min(canvas.width,Math.ceil(total[2])),Math.min(canvas.height,Math.ceil(total[3]))];
  if(result[2]<=result[0]||result[3]<=result[1])throw Error('Geometry has no extent inside the source canvas');
  return result;
}

export const GEOMETRY_EXAMPLES = Object.freeze([
  {name: '圆头虚线', primitives: [{type: 'line', x1: 12, y1: 24, x2: 148, y2: 24, stroke: '#335577', stroke_width: 3, stroke_linecap: 'round', stroke_dasharray: [8, 6]}]},
  {name: '圆角空心框', primitives: [{type: 'rect', x: 12, y: 12, width: 136, height: 76, rx: 10, ry: 10, fill: 'none', stroke: '#335577', stroke_width: 2}]},
  {name: '上半圆弧', primitives: [{type: 'arc', cx: 80, cy: 60, rx: 40, ry: 40, start_angle_deg: 180, sweep_angle_deg: 180, stroke: '#335577', stroke_width: 3}]},
]);

export const GEOMETRY_MODEL_GUIDE = `几何参数协议 v${GEOMETRY_SPEC_VERSION}：闭合图元支持与文字相同的 fill_gradient 或 fill_pattern。描边可用 stroke_gradient，格式与 fill_gradient 相同，开放线也可使用。图元外光用 outer_glow 数组，1–2 项，每项 {color,blur_px,opacity?,offset_x_px:0,offset_y_px:0}，模糊半径不超过512px，窄光在前、宽光在后。
先识别最简单的图形类型，再估计真实笔画参数，最后选择样式。bbox仅定位范围，不是填满整个窗口的指令。输出结构为 {primitives:[...],clip_to_viewport:false}，clip_to_viewport可省略；每个图元含type，只填写该类型字段和必要样式，禁止SVG字符串、原始path/d、CSS、URL和transform代码。
坐标固定为图1 crop 原生像素，左上(0,0)、向右x增、向下y增；允许小数，1单位=1像素，不使用0–1000归一化或百分比。crop在原图的位置、viewBox、图层z_index由运行器管理，不重复提供。primitives按先后绘制，后项覆盖前项；每项先填充后描边。
图元：
${Object.entries(GEOMETRY_TYPES).map(([type, v]) => `- ${type}：${v.description}`).join('\n')}
样式：fill/stroke仅#RRGGBB或none，默认均none，至少一个需有颜色。开放线/折线/弧/曲线必须stroke有色或提供stroke_gradient、fill=none；闭合图形可仅填充、仅描边或两者都有。启用描边时stroke_width默认1且>0，指中心线两侧各占一半的总宽度；无描边时忽略线宽。
stroke_linecap=butt(默认平头)/round(圆头)/square(方头)；round/square会在端点外多出半个线宽。stroke_linejoin=miter(默认尖角)/round/bevel；stroke_miterlimit默认4，范围[1,100]，尖角过长会切成斜角。
stroke_dasharray默认[]表示实线；虚线用有限非负长度交替表示[实段,空段,...]，总长度必须>0，奇数项重复整组成为偶数项；圆点线可用[0,间距]+round。stroke_dashoffset默认0，表示沿路径的虚线相位，正值让图案向路径起点方向移动；实线忽略此值，虚线偏移须有限。虚线长度及偏移不按窗口大小设上限。
opacity、fill_opacity、stroke_opacity均默认1且在[0,1]；整体opacity作用于该图元完成填充和描边后的合成结果。无半透明依据时用1，边缘抗锯齿由渲染器处理，不把抗锯齿误作整体半透明。fill_rule=nonzero(默认)/evenodd用于闭合自交区域。
可选rotation={angle_deg,cx,cy}明确旋转中心，角度须有限并按360°周期归一化、正值顺时针；先定义未旋转几何，再旋转，线宽保持不变。已经给出最终坐标的线/折线不要再次旋转。
默认几何坐标及完整圆/椭圆须在窗口内，非负有限圆角rx/ry分别压到width/2、height/2；旋转、描边与端点的外扩也应留足空间。输出始终裁切到窗口。只有真实来源裁切或弧/曲线辅助几何需要跨出窗口时才设置clip_to_viewport=true：x允许[-W,2W]，y允许[-H,2H]，宽/半径≤2W，高/半径≤2H；不能靠裁切隐藏错误范围，应按现有范围修订协议扩框。
零长度line配合round端帽可以表达圆点，其它端帽仍要求非零长度。圆弧起始角按360°周期归一化，扫角仍须0<绝对值≤360。圆弧的角度在未旋转椭圆上定义为(cx+rx*cos(a),cy+ry*sin(a))，不是任意椭圆上的极角。优先完整circle/ellipse，局部圆弧才用arc；默认open不画两端连线。闭合贝塞尔的closed=true会加直线封口，不代表自动平滑闭合。多个简单图元可表达同一个符号，如箭头用line+polygon，不能夹带本层excludes内容。
以下是独立示例（画布160×100，仅说明字段，必须根据实际图1重新测量，不能照抄数值）：${GEOMETRY_EXAMPLES.map(example => example.name + '：' + JSON.stringify({primitives: example.primitives})).join('\n')}
参数足以绘制不等于参数已经正确，缺少抠图参考不妨碍提出候选；未知隐藏部分、颜色与透明度歧义须保留证据和不确定性。`;
