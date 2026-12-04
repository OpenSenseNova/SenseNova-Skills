const finite = Number.isFinite;
const positive = n => finite(n) && n > 0;
const unit = n => finite(n) && n >= 0 && n <= 1;
const color = s => typeof s === 'string' && /^#[0-9a-f]{6}$/i.test(s);
const pair = (v, check = finite) => Array.isArray(v) && v.length === 2 && v.every(check);
const list = (v, min, max) => Array.isArray(v) && v.length >= min && v.length <= max;

function requireValue(ok, where) {
  if (!ok) throw Error('Invalid background parameter: ' + where);
}
function keys(value, allowed, where) {
  requireValue(value && typeof value === 'object' && !Array.isArray(value), where);
  for (const key of Object.keys(value)) requireValue(allowed.includes(key), where + '.' + key);
}
function geometry(shape, where, mark) {
  const fields = {rect:['x','y','width','height'], ellipse:['center','radii'], polygon:['points'],
    circle:['center','radius'], line:['start','end','width']};
  requireValue((mark ? ['rect','circle','line'] : ['rect','ellipse','polygon']).includes(shape?.type), where+'.type');
  keys(shape, ['type', ...fields[shape.type], ...(mark ? ['color','opacity'] : [])], where);
  if (mark) {
    requireValue(color(shape.color), where+'.color');
    if ('opacity' in shape) requireValue(unit(shape.opacity), where+'.opacity');
  }
  switch (shape.type) {
    case 'rect': requireValue([shape.x,shape.y].every(finite) && [shape.width,shape.height].every(positive), where); break;
    case 'ellipse': requireValue(pair(shape.center) && pair(shape.radii,positive), where); break;
    case 'polygon': requireValue(list(shape.points,3,32) && shape.points.every(p=>pair(p)), where+'.points'); break;
    case 'circle': requireValue(pair(shape.center) && positive(shape.radius), where); break;
    case 'line': requireValue(pair(shape.start) && pair(shape.end) && positive(shape.width), where); break;
  }
}
function validatePaint(p, where, legacy=false) {
  const fields = {solid:['color'],linear_gradient:['start','end','stops'],
    radial_gradient:['center','radii','rotation_deg','stops'],pattern:['size','origin','rotation_deg','marks']};
  requireValue(p && Object.hasOwn(fields,p.type),where+'.type');
  keys(p,['type',...fields[p.type]],where);
  if ('rotation_deg' in p) requireValue(finite(p.rotation_deg),where+'.rotation_deg');
  if (p.type==='solid') return requireValue(color(p.color),where+'.color');
  if (p.type==='pattern') {
    requireValue(pair(p.size,positive) && pair(p.origin),where+'.size/origin');
    requireValue(list(p.marks,1,16),where+'.marks');
    return p.marks.forEach((m,i)=>geometry(m,where+'.marks['+i+']',true));
  }
  if (p.type==='radial_gradient') requireValue(pair(p.center) && pair(p.radii,positive),where+'.center/radii');
  else requireValue(pair(p.start) && pair(p.end) && p.start.some((n,i)=>n!==p.end[i]),where+'.start/end');
  requireValue(list(p.stops,2,legacy?Infinity:16),where+'.stops');
  p.stops.forEach((s,i)=>{
    const loc=where+'.stops['+i+']';
    keys(s,legacy?['offset','color']:['offset','color','opacity'],loc);
    requireValue(color(s.color) && unit(s.offset) && (i===0?s.offset===0:s.offset>p.stops[i-1].offset),loc);
    if ('opacity' in s) requireValue(unit(s.opacity),loc+'.opacity');
  });
  requireValue(p.stops.at(-1).offset===1,where+'.stops must cover [0,1]');
}
// 预算按裁切后区域在图案坐标中的外包框计算，避免极小周期在 PPT 中展开成无界数量的路径。
function patternCost({paint,region},canvas) {
  if(paint.type!=='pattern')return 0;
  let left=0,top=0,right=canvas.width,bottom=canvas.height;
  if(region){
    let xs,ys;
    if(region.type==='polygon'){xs=region.points.map(p=>p[0]);ys=region.points.map(p=>p[1]);}
    else if(region.type==='rect'){xs=[region.x,region.x+region.width];ys=[region.y,region.y+region.height];}
    else{xs=[region.center[0]-region.radii[0],region.center[0]+region.radii[0]];ys=[region.center[1]-region.radii[1],region.center[1]+region.radii[1]];}
    left=Math.max(left,Math.min(...xs));right=Math.min(right,Math.max(...xs));
    top=Math.max(top,Math.min(...ys));bottom=Math.min(bottom,Math.max(...ys));
  }
  if(left>=right||top>=bottom)return 0;
  const a=(paint.rotation_deg??0)*Math.PI/180,c=Math.abs(Math.cos(a)),s=Math.abs(Math.sin(a));
  const w=right-left,h=bottom-top;
  return (Math.ceil((w*c+h*s)/paint.size[0])+1)*(Math.ceil((h*c+w*s)/paint.size[1])+1)*paint.marks.length;
}
export function validateBackgroundSpec(spec,canvas) {
  if (spec?.type==='layered') {
    keys(spec,['type','base_color','layers'],'background');
    requireValue(color(spec.base_color),'base_color');
    requireValue(list(spec.layers,0,16),'layers');
    spec.layers.forEach((layer,i)=>{
      const loc='layers['+i+']';
      keys(layer,['region','paint','opacity'],loc);
      if ('opacity' in layer) requireValue(unit(layer.opacity),loc+'.opacity');
      if ('region' in layer) geometry(layer.region,loc+'.region',false);
      validatePaint(layer.paint,loc+'.paint');
    });
    requireValue(spec.layers.reduce((n,layer)=>n+patternCost(layer,canvas),0)<=250000,'layers: editable pattern budget exceeds 250000 repeated marks');
  } else {
    requireValue(['solid','linear_gradient'].includes(spec?.type),'type');
    validatePaint(spec,'background',true);
    if (spec.type==='linear_gradient')
      requireValue([...spec.start,...spec.end].every((v,i)=>v>=0 && v<=(i%2?canvas.height:canvas.width)),'linear gradient coordinates');
  }
}

function element(shape,style) {
  switch(shape.type) {
    case 'rect': return `<rect x="${shape.x}" y="${shape.y}" width="${shape.width}" height="${shape.height}" ${style}/>`;
    case 'ellipse': return `<ellipse cx="${shape.center[0]}" cy="${shape.center[1]}" rx="${shape.radii[0]}" ry="${shape.radii[1]}" ${style}/>`;
    case 'polygon': return `<polygon points="${shape.points.map(p=>p.join(',')).join(' ')}" ${style}/>`;
    case 'circle': return `<circle cx="${shape.center[0]}" cy="${shape.center[1]}" r="${shape.radius}" ${style}/>`;
    case 'line': return `<line x1="${shape.start[0]}" y1="${shape.start[1]}" x2="${shape.end[0]}" y2="${shape.end[1]}" stroke-width="${shape.width}" ${style}/>`;
  }
}
function definition(p,id) {
  if(p.type==='pattern') {
    const marks=p.marks.map(m=>element(m,`${m.type==='line'?'stroke':'fill'}="${m.color}" opacity="${m.opacity??1}"`)).join('');
    return `<pattern id="${id}" patternUnits="userSpaceOnUse" width="${p.size[0]}" height="${p.size[1]}" patternTransform="translate(${p.origin.join(' ')}) rotate(${p.rotation_deg??0})" overflow="hidden">${marks}</pattern>`;
  }
  const stops=p.stops.map(s=>`<stop offset="${s.offset}" stop-color="${s.color}" stop-opacity="${s.opacity??1}"/>`).join('');
  if(p.type==='linear_gradient')return `<linearGradient id="${id}" gradientUnits="userSpaceOnUse" x1="${p.start[0]}" y1="${p.start[1]}" x2="${p.end[0]}" y2="${p.end[1]}">${stops}</linearGradient>`;
  return `<radialGradient id="${id}" gradientUnits="userSpaceOnUse" cx="0" cy="0" r="1" gradientTransform="translate(${p.center.join(' ')}) rotate(${p.rotation_deg??0}) scale(${p.radii.join(' ')})">${stops}</radialGradient>`;
}
export function backgroundSvg(spec,canvas) {
  validateBackgroundSpec(spec,canvas);
  const {width,height}=canvas, full={type:'rect',x:0,y:0,width,height};
  const defs=[],body=[];
  if(spec.type==='layered') body.push(element(full,`fill="${spec.base_color}"`));
  for(const [i,{paint,region=full,opacity=1}] of (spec.layers??[{paint:spec}]).entries()) {
    const id='bg-paint-'+i;
    if(paint.type!=='solid') defs.push(definition(paint,id));
    body.push(element(region,`fill="${paint.type==='solid'?paint.color:'url(#'+id+')'}" opacity="${opacity}"`));
  }
  return `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}" viewBox="0 0 ${width} ${height}"><defs>${defs.join('')}</defs>${body.join('')}</svg>`;
}
