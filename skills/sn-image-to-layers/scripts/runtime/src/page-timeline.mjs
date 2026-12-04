import {AsyncLocalStorage} from 'node:async_hooks';
import {randomUUID,createHash} from 'node:crypto';
import {existsSync,mkdirSync,writeFileSync,renameSync} from 'node:fs';
import path from 'node:path';

const retries=new AsyncLocalStorage();
const lanes=new AsyncLocalStorage(), completions=new WeakMap(), poolIds=new WeakMap();
let trace, root, events=[], counter=0;
const processId=randomUUID();
const id=()=>processId+'-'+(++counter);
const now=()=>Number(process.hrtime.bigint()/1000n);

// 同一执行分支隐式串行；显式依赖只在开工、交付或真正等待时连接。
export function point(label,fields={},deps=[],name) {
  if(!trace)return;
  const lane=lanes.getStore()??root;
  const node={id:name??id(),us:now(),label,deps:[...new Set([lane.last,...deps].filter(Boolean))],...fields};
  events.push(node);
  lane.last=node.id;
  return node.id;
}

// 每个进程收尾时发布一个分片，图层执行中不逐事件写共享盘。
function flush() {
  if(!trace)return;
  try{
    mkdirSync(trace.dir,{recursive:true});
    const body=events.map(event=>JSON.stringify(event)).join('\n')+'\n';
    const sha256=createHash('sha256').update(body).digest('hex');
    const file=path.join(trace.dir,trace.file+'.jsonl');
    writeFileSync(file+'.pending',JSON.stringify({version:1,sha256})+'\n'+body);
    renameSync(file+'.pending',file);
  }catch(error){console.warn('写入单页时间线失败',error.message);}
}

export function beginPage(output) {
  events=[];
  const key=randomUUID();
  const ledger=existsSync(path.join(output,'diagnostics'))||process.env.LAYER_BOX_LAYOUT==='1'?'diagnostics':'metadata';
  trace={dir:path.join(output,ledger,'timelines',key),file:'page'};
  root={};point('input_start',{},[],'start');
  return key;
}
export function discardPage() {
  if(trace?.file==='page'){trace=null;root=null;events=[];}
}
export function finishPage() {
  if(trace){point('result_published',{},[],'finish');flush();discardPage();}
}
export function childLink() {
  if(!trace)return {};
  const file=id(), start=point('spawn'), end=file+'-exit';
  return {env:{LAYER_PAGE_TIMELINE:JSON.stringify({dir:trace.dir,file,start,end})},end};
}
if(process.env.LAYER_PAGE_TIMELINE){
  try{
    const link=JSON.parse(process.env.LAYER_PAGE_TIMELINE);
    if(['dir','file','start','end'].every(k=>typeof link[k]==='string'))trace=link;
  }catch(error){console.warn('读取单页时间线连接失败',error.message);}
  delete process.env.LAYER_PAGE_TIMELINE;
  if(trace){
    root={last:trace.start};
    point('child_start');
    process.once('exit',()=>{point('child_exit',{},[],trace.end);flush();});
  }
}

export function branch(label,fn,deps=[]) {
  if(!trace)return fn();
  const last=point(label), end=id();
  const task=lanes.run({last},async()=>{
    point(label,{},deps);
    try{return await fn();}finally{point('branch_done',{},[],end);}
  });
  completions.set(task,end);
  return task;
}
// 先记到达等待点，再连生产者的完成点，保留调用者等待之前的独立工作。
export function after(task,deps=[]) {
  if(!trace)return task;
  const end=completions.get(task);
  if(end)deps=[...deps,end];
  if(!deps.length)return task;
  point('await');
  return Promise.resolve(task).finally(()=>point('joined',{},deps));
}
export function all(tasks,settled=false) {
  const list=Array.from(tasks);
  const task=settled?Promise.allSettled(list):Promise.all(list);
  return after(task,list.map(p=>completions.get(p)).filter(Boolean));
}

export function poolRequest(pool,resource,limit,priority='normal') {
  if(!trace)return;
  if(!poolIds.has(pool))poolIds.set(pool,id());
  return {key:poolIds.get(pool),resource,limit,priority,lease:point('pool_request')};
}
export function poolLimit(pool,oldLimit,limit) {
  if(trace && poolIds.has(pool) && limit!==oldLimit)unsupported('capacity_changed');
}
export function poolGrant(reservation,waitUs) {
  if(reservation)reservation.granted=point('grant',{...reservation,wait_us:waitUs},[reservation.lease]);
}
export function release(reservation) {
  if(reservation)point('release',{lease:reservation.lease},[reservation.granted]);
}
export function sharedRequest(resource) {
  if(trace)return {key:'shared:'+resource,resource,scope:'shared',lease:point('shared_request')};
}
export function unsupported(reason){point('unavailable',{reason});}
export function retryOperation(attempt,kind,fn) {
  return trace && attempt>1 ? retries.run({attempt,kind},fn) : fn();
}
export function retryContext(){return retries.getStore();}
export async function backoff(fn,kind='model_service') {
  if(!trace)return fn();
  const start=point('retry_sleep');
  try{return await fn();}finally{point('retry_wake',{sleep_start:start,kind});}
}
