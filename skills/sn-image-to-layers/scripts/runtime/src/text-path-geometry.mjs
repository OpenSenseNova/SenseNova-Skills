// 基线弧长采样；移植自标注平台的独立几何实现，生产运行不依赖平台。
export const kinds={line:'直线',arc:'圆弧（三点）',ellipse:'圆 / 椭圆弧',quadratic:'二次贝塞尔',cubic:'三次贝塞尔',polyline:'折线',path:'自定义路径'};
const point=(x,y)=>[x,y],mix=(a,b,t)=>a.map((v,i)=>v+(b[i]-v)*t),dist=(a,b)=>Math.hypot(a[0]-b[0],a[1]-b[1]);
export function initialPath(kind,w,h,baseline=h*.8){
 const p=[[0,baseline],[w/2,baseline+h*.35],[w,baseline]];
 const geometry=kind==='ellipse'?{type:kind,points:[[w/2,baseline]],rx:w/2,ry:Math.max(10,h),start_deg:180,sweep_deg:-180}
 :kind==='path'?{type:kind,commands:[['M',0,baseline],['C',w/3,baseline+h,w*2/3,baseline+h,w,baseline]]}
 :{type:kind,points:kind==='line'?[p[0],p[2]]:kind==='cubic'?[p[0],[w/3,baseline+h*.5],[w*2/3,baseline+h*.5],p[2]]:p};
 return {version:1,coordinate_system:'text_box_pixels',geometry,align:'center',start_offset_px:0,normal_offset_px:0,orientation:'tangent',reverse:false,fit:'natural',overflow:'extend'};
}
export function commands(g){
 const p=g.points;
 if(g.type==='path')return g.commands;
 if(g.type==='line'||g.type==='polyline')return p.map((v,i)=>[i?'L':'M',...v]);
 if(g.type==='quadratic')return [['M',...p[0]],['Q',...p[1],...p[2]]];
 if(g.type==='cubic')return [['M',...p[0]],['C',...p[1],...p[2],...p[3]]];
 if(g.type==='arc'){
  const [a,b,c]=p,det=2*(a[0]*(b[1]-c[1])+b[0]*(c[1]-a[1])+c[0]*(a[1]-b[1]));
  if(Math.abs(det)<1e-6)return [['M',...a],['L',...c]];
  const q=p.map(v=>v[0]**2+v[1]**2),cx=(q[0]*(b[1]-c[1])+q[1]*(c[1]-a[1])+q[2]*(a[1]-b[1]))/det,
   cy=(q[0]*(c[0]-b[0])+q[1]*(a[0]-c[0])+q[2]*(b[0]-a[0]))/det;
  const angle=v=>Math.atan2(v[1]-cy,v[0]-cx),norm=v=>(v+Math.PI*4)%(Math.PI*2),start=angle(a),end=norm(angle(c)-start),mid=norm(angle(b)-start),sweep=mid<=end?end:end-Math.PI*2;
  return ellipseCommands([cx,cy],dist(a,[cx,cy]),dist(a,[cx,cy]),start*180/Math.PI,sweep*180/Math.PI);
 }
 if(g.type==='ellipse')return ellipseCommands(p[0],g.rx,g.ry,g.start_deg,g.sweep_deg);
 throw Error('未知路径类型');
}
function ellipseCommands([cx,cy],rx,ry,start,sweep){
 const at=a=>[cx+rx*Math.cos(a),cy+ry*Math.sin(a)],r=start*Math.PI/180,delta=sweep*Math.PI/180,n=Math.max(1,Math.ceil(Math.abs(delta)/(Math.PI/2))),out=[['M',...at(r)]];
 for(let i=0;i<n;i++){
  const a=r+delta*i/n,b=r+delta*(i+1)/n,k=4/3*Math.tan((b-a)/4),p=at(a),q=at(b);
  out.push(['C',p[0]-k*rx*Math.sin(a),p[1]+k*ry*Math.cos(a),q[0]+k*rx*Math.sin(b),q[1]-k*ry*Math.cos(b),...q]);
 }
 return out;
}
export const pathD=g=>commands(g).map(c=>c.join(' ')).join(' ');
export function parsePath(text){
 const tokens=text.match(/[MLQCZ]|[-+]?(?:\d*\.\d+|\d+\.?\d*)(?:e[-+]?\d+)?/gi)||[];
 if(text.replace(/[MLQCZ]|[-+]?(?:\d*\.\d+|\d+\.?\d*)(?:e[-+]?\d+)?|[\s,]/gi,''))throw Error('自定义路径使用绝对坐标 M / L / Q / C / Z');
 const out=[],arity={M:2,L:2,Q:4,C:6,Z:0};let i=0;
 while(i<tokens.length){const cmd=tokens[i++];if(!(cmd in arity))throw Error('每段请显式填写大写路径指令');const args=tokens.slice(i,i+arity[cmd]).map(Number);if(args.length!==arity[cmd]||!args.every(Number.isFinite))throw Error('路径坐标无效');out.push([cmd,...args]);i+=arity[cmd];}
 if(!out.length||out[0][0]!=='M'||out.slice(1).some(c=>c[0]==='M')||out.slice(0,-1).some(c=>c[0]==='Z')||out.length>256)throw Error('路径必须是单个连续子路径（最多 256 段）');
 return out;
}
export function samplePath(record){
 const out=[],push=p=>{if(!out.length||dist(out.at(-1),p)>1e-9)out.push(p);};let cursor,first;
 const curve=(points,depth=0)=>{
  const chord=dist(points[0],points.at(-1)),polygon=points.slice(1).reduce((n,p,i)=>n+dist(points[i],p),0);
  if(depth>=14||polygon-chord<.005){push(points.at(-1));return;}
  const levels=[points];while(levels.at(-1).length>1)levels.push(levels.at(-1).slice(1).map((p,i)=>mix(levels.at(-1)[i],p,.5)));
  curve(levels.map(p=>p[0]),depth+1);curve(levels.map(p=>p.at(-1)).reverse(),depth+1);
 };
 for(const c of commands(record.geometry)){
  if(c[0]==='M'){cursor=first=c.slice(1);push(cursor);}
  else if(c[0]==='Z'){push(first);cursor=first;}
  else {const p=[];for(let i=1;i<c.length;i+=2)p.push(point(c[i],c[i+1]));if(c[0]==='L')push(p[0]);else curve([cursor,...p]);cursor=p.at(-1);}
 }
 if(record.reverse)out.reverse();
 const lengths=[0];for(let i=1;i<out.length;i++)lengths.push(lengths.at(-1)+dist(out[i-1],out[i]));
 const length=lengths.at(-1);if(!Number.isFinite(length)||length<.01)throw Error('基线路径长度必须大于 0');
 const at=s=>{
  let lo=1,hi=out.length-1;while(lo<hi){const mid=(lo+hi)>>1;if(lengths[mid]<s)lo=mid+1;else hi=mid;}
  const i=s<=0?1:s>=length?out.length-1:lo,a=out[i-1],b=out[i],d=lengths[i]-lengths[i-1],t=(s-lengths[i-1])/d;
  return {x:a[0]+(b[0]-a[0])*t,y:a[1]+(b[1]-a[1])*t,angle:Math.atan2(b[1]-a[1],b[0]-a[0])};
 };
 return {points:out,length,at};
}
export function translateGeometry(g,dx,dy){
 if(g.points)g.points=g.points.map(([x,y])=>[x+dx,y+dy]);
 if(g.commands)g.commands=g.commands.map(c=>[c[0],...c.slice(1).map((v,i)=>v+(i%2?dy:dx))]);
}
