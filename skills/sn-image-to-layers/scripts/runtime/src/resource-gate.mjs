import {sharedRequest,poolGrant,release,unsupported} from './page-timeline.mjs';
import net from 'node:net';
import {beginRecord, withIdentity} from './runtime-metadata.mjs';
import {readFileSync,watchFile} from 'node:fs';

const subscribers=new Set();
let watchedFile;

// 批次共享池控制实际放行；同步进程内池，使已经排队的任务也能用到新增额度。
export function followBatchLimit(pool,kind){
  const file=process.env.LAYER_CONCURRENCY_FILE;
  if(!kind||!file)return;
  const value=JSON.parse(readFileSync(file,'utf8')).limits[kind];
  if(Number.isSafeInteger(value)&&value>0)pool.setLimit(value);
  subscribers.add({kind,ref:new WeakRef(pool)});
  if(watchedFile)return;
  watchedFile=file;
  watchFile(file,{persistent:false,interval:500},()=>{
    let limits;
    try{limits=JSON.parse(readFileSync(file,'utf8')).limits;}
    catch(error){
      if(error.code!=='ENOENT')console.error('读取批次并发失败，继续使用当前额度',error.message);
      return;
    }
    for(const entry of subscribers){
      const target=entry.ref.deref(),value=limits[entry.kind];
      if(!target)subscribers.delete(entry);
      else if(Number.isSafeInteger(value)&&value>0)target.setLimit(value);
    }
  });
}

export function gateState(resource) {
  return {resource:resource.toLowerCase(),status:'pending'};
}

export async function acquireResourceGate(resource, record = {}, phase) {
  const gate = record.shared_gate ??= gateState(resource);
  const port = process.env['LAYER_' + resource + '_GATE_PORT'];
  if (!port) {
    Object.assign(gate, {status:'not_configured',wait_ms:0});
    return null;
  }
  const reservation=sharedRequest(resource);
  gate.status = 'waiting';
  gate.client_requested_at = new Date().toISOString();
  const requested = performance.now();
  const timed = process.env.LAYER_GATE_TIMING_VERSION === '1';
  return new Promise((resolve,reject) => {
    const socket = net.createConnection({host:'127.0.0.1',port:Number(port)});
    let buffer = '', timer;
    function admit() {
      clearTimeout(timer);
      socket.off('data',onData);
      if (gate.status === 'waiting') gate.status = 'unmeasured';
      if(reservation){
        if(gate.status==='admitted' && Number.isSafeInteger(gate.limit) && gate.limit>0){
          if(gate.requested_epoch!=null && gate.requested_epoch!==gate.epoch)unsupported('capacity_changed');
          gate.timeline_lease=reservation.lease;
          Object.assign(reservation,{limit:gate.limit,epoch:gate.epoch});
          poolGrant(reservation,gate.wait_us??gate.wait_ms*1000);
          socket.timelineLease=reservation;
        }else unsupported('shared_gate_receipt_missing');
      }
      resolve(socket);
    }
    function fail(error) {
      clearTimeout(timer);
      if (gate.status !== 'waiting') return;
      gate.status = 'error';
      unsupported('shared_gate_admission_failed');
      socket.destroy();
      reject(Object.assign(error,{failure:{stage:resource === 'MODEL' ? 'model_gate' : 'resource_gate',
        category:'local_dependency',code:error.code ?? 'GATE_CLOSED',retryable:true,message:error.message}}));
    }
    function onData(chunk) {
      if (!gate.client_granted_at) {
        gate.client_granted_at = new Date().toISOString();
        gate.client_elapsed_ms = Math.round(performance.now()-requested);
      }
      if (!timed) return admit();
      buffer += chunk.toString('ascii');
      if (buffer.includes('\n')) {
        try {
          const receipt = JSON.parse(buffer.slice(1,buffer.indexOf('\n')));
          if (receipt.status === 'admitted' && Number.isSafeInteger(receipt.wait_ms) && receipt.wait_ms >= 0)
            Object.assign(gate,receipt);
        } catch { /* 旧或异常回执仍可放行，耗时标记为缺失。 */ }
        return admit();
      }
      if (buffer.length > 1024) return admit();
      // 名额已经发放，仅在新旧版本混用或回执分片时等候后半帧。
      timer ??= setTimeout(admit,250);
    }
    socket.once('error',fail);
    socket.on('data',onData);
    socket.once('end',() => {if(gate.status==='waiting'){if(buffer)admit();else fail(Error(resource+' gate closed before admission'));}});
    if (phase) socket.once('connect',() => socket.write(JSON.stringify({phase})+'\n'));
  });
}

export function releaseResourceGate(socket){
  if(socket){release(socket.timelineLease);socket.end();}
}

export async function withResourceGate(resource,fn,subject = {}) {
  const phase = resource === 'PLANNING' ? 'planning' : 'text_reconstruction';
  const record = {shared_gate:gateState(resource)};
  // 写入初始账本可与排队并行，最终回执在初始记录写完后覆盖。
  const journal = withIdentity(subject,() => beginRecord('gate_wait',phase,{shared_gate:{...record.shared_gate}}))
    .catch(error => console.warn('写入名额计时失败',error.message));
  const finish = status => journal.then(entry => entry?.finish({status,shared_gate:record.shared_gate}))
    .catch(error => console.warn('写入名额计时失败',error.message));
  let slot;
  try { slot = await acquireResourceGate(resource,record); }
  catch (error) { await finish('error'); throw error; }
  const saved = finish('success');
  try { return await fn(); } finally { releaseResourceGate(slot); await saved; }
}
