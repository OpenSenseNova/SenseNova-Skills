import {samplePath} from './text-path-geometry.mjs';
import {svgPrimitives} from './text-paint.mjs';

const finite=n=>Number.isFinite(n)&&Math.abs(n)<=100000;
const keys=(v,allowed)=>v&&typeof v==='object'&&!Array.isArray(v)&&Object.keys(v).every(k=>allowed.includes(k));
export function normalizeBaselinePath(line){
  const value=line.baseline_path;
  if(!keys(value,['version','coordinate_system','geometry','align','start_offset_px','normal_offset_px','orientation','reverse','fit','overflow']))throw Error('invalid_baseline_path');
  const record={version:1,coordinate_system:'text_box_pixels',align:'left',start_offset_px:0,normal_offset_px:0,orientation:'tangent',reverse:false,fit:'natural',overflow:'extend',...value};
  if(record.version!==1||record.coordinate_system!=='text_box_pixels'||!['left','center','right'].includes(record.align)||!['tangent','upright'].includes(record.orientation)||!['natural','spacing','stretch'].includes(record.fit)||!['extend','clip'].includes(record.overflow)||typeof record.reverse!=='boolean'||!finite(record.start_offset_px)||!finite(record.normal_offset_px))throw Error('invalid_baseline_path');
  const g=record.geometry,counts={line:2,arc:3,quadratic:3,cubic:4,ellipse:1};
  if(g?.type==='path'){
    const arity={M:3,L:3,Q:5,C:7,Z:1},c=g.commands;
    if(!keys(g,['type','commands'])||!Array.isArray(c)||c.length<2||c.length>256||c.some(p=>!Array.isArray(p)||p.length!==arity[p[0]]||!p.slice(1).every(finite))||c[0][0]!=='M'||c.slice(1).some(p=>p[0]==='M')||c.slice(0,-1).some(p=>p[0]==='Z'))throw Error('invalid_baseline_path_geometry');
  }else{
    if(!keys(g,g?.type==='ellipse'?['type','points','rx','ry','start_deg','sweep_deg']:['type','points'])||!Array.isArray(g.points)||g.points.some(p=>!Array.isArray(p)||p.length!==2||!p.every(finite))||!(g.type in counts||g.type==='polyline')||(g.type==='polyline'?g.points.length<2||g.points.length>256:g.points.length!==counts[g.type]))throw Error('invalid_baseline_path_geometry');
    if(g.type==='ellipse'&&(![g.rx,g.ry,g.start_deg,g.sweep_deg].every(finite)||g.rx<=0||g.ry<=0||!g.sweep_deg||Math.abs(g.sweep_deg)>360))throw Error('invalid_baseline_path_geometry');
  }
  if(line.content_type!=='formula'&&/[\n\r\t]/.test(line.text)||line.content_type==='formula'&&record.fit!=='natural')throw Error('invalid_baseline_path: one visual line; formulas require natural fit');
  if(line.writing_mode&&line.writing_mode!=='horizontal-tb'||line.rotation_deg||line.skew_x_deg)throw Error('invalid_baseline_path: path supplies orientation; omit rotation, shear and vertical flow');
  samplePath(record);
  return structuredClone(record);
}

export function pathLayoutInput(line){
  if(!line.baseline_path)return line;
  const {baseline_path,ink_bbox,...plain}=line;
  return {...plain,bbox:[0,0,line.bbox[2],line.bbox[3]],baseline_y:0,rotation_deg:0,skew_x_deg:0,align:'left',writing_mode:'horizontal-tb'};
}
export function transformBounds(b,m){
  const p=[[b[0],b[1]],[b[2],b[1]],[b[0],b[3]],[b[2],b[3]]].map(([x,y])=>[m[0]*x+m[2]*y+m[4],m[1]*x+m[3]*y+m[5]]);
  return [Math.min(...p.map(p=>p[0])),Math.min(...p.map(p=>p[1])),Math.max(...p.map(p=>p[0])),Math.max(...p.map(p=>p[1]))];
}
// 以塑形后的源码簇作为移动单元，公式整体移动；填充和阴影在最终页面坐标绘制。
export function placeOnPath(fragment,line,{origin,baseline}){
  const record=line.baseline_path,route=samplePath(record),groups=new Map(),formula=line.content_type==='formula';
  for(const unit of fragment.units??svgPrimitives(fragment.markup)){
    const key=formula?'formula':`${unit.start}:${unit.end}`;
    if(!groups.has(key))groups.set(key,[]);
    groups.get(key).push(unit);
  }
  const spans=[...groups.values()].map(units=>{const b=units.map(u=>u.decorations?.underline?.bounds??u.bounds??fragment.bounds);return {units,left:Math.min(...b.map(b=>b[0])),right:Math.max(...b.map(b=>b[2]))};}).sort((a,b)=>a.left-b.left);
  const width=Math.max(origin,...spans.map(s=>s.right))-origin,scale=record.fit==='stretch'?route.length/Math.max(.01,width):1,
    spread=record.fit==='spacing'&&spans.length>1?(route.length-width)/(spans.length-1):0,
    total=record.fit==='natural'||spans.length<2&&record.fit==='spacing'?width:route.length,
    offset=(record.align==='center'?(route.length-total)/2:record.align==='right'?route.length-total:0)+record.start_offset_px;
  const units=[],placements=[],warnings=[];
  if(offset<0||offset+total>route.length+.1)warnings.push({code:'path_overflow',overflow:record.overflow});
  if(spread<0)warnings.push({code:'path_negative_spacing'});
  for(const [index,span] of spans.entries()){
    const center=(span.left+span.right)/2,distance=offset+(center-origin)*scale+index*spread;
    if(record.overflow==='clip'&&(distance<0||distance>route.length))continue;
    const p=route.at(distance),angle=record.orientation==='tangent'?p.angle:0,c=Math.cos(angle),s=Math.sin(angle),
      x=line.bbox[0]+p.x-Math.sin(p.angle)*record.normal_offset_px,y=line.bbox[1]+p.y+Math.cos(p.angle)*record.normal_offset_px,
      m=[c*scale,s*scale,-s,c,x-c*scale*center+s*baseline,y-s*scale*center-c*baseline];
    placements.push({start:span.units[0].start,end:span.units[0].end,distance,baseline:[x,y],angle,matrix:m});
    for(const u of span.units)units.push({...u,bounds:transformBounds(u.bounds??fragment.bounds,m),
      ...(u.paint_bounds?{paint_bounds:transformBounds(u.paint_bounds,m)}:{}),
      ...(u.decoration_geometry?{decoration_bounds_matrix:m}:{}),
      ...(u.decorations?{decorations:Object.fromEntries(Object.entries(u.decorations).map(([k,d])=>[k,{...d,bounds:transformBounds(d.bounds,m)}]))}:{}),
      ancestors:[`<g transform="matrix(${m.join(' ')})">`,...u.ancestors]});
  }
  const bounds=units.length?[Math.min(...units.map(u=>u.bounds[0])),Math.min(...units.map(u=>u.bounds[1])),Math.max(...units.map(u=>u.bounds[2])),Math.max(...units.map(u=>u.bounds[3]))]:[line.bbox[0],line.bbox[1],line.bbox[0],line.bbox[1]];
  return {fragment:{units,bounds},placements,warnings};
}
