import {retryContext} from './page-timeline.mjs';
import {AsyncLocalStorage} from 'node:async_hooks';
import {randomUUID} from 'node:crypto';
import {existsSync} from 'node:fs';
import path from 'node:path';
import {mkdir, writeFile, rename, readFile, readdir} from 'node:fs/promises';

export const diagnosticsDir=root=>existsSync(path.join(root,'diagnostics'))?path.join(root,'diagnostics'):path.join(root,'metadata');
export const metadataSummary=root=>path.join(root,existsSync(path.join(root,'diagnostics'))?'diagnostics':'','runtime-metadata.json');

const context = new AsyncLocalStorage();
const localPool = new AsyncLocalStorage();

export function withLocalPool(resource, wait_ms, fn) {
  return localPool.run({resource,id:randomUUID(),wait_ms},fn);
}

export function imageRequestTiming(row) {
  return !row.requestReused && !(row.atlas && Object.hasOwn(row.atlas,'cell'));
}

let base = {};

export function configureMetadata(root, identity = {}) {
  base = {root: path.resolve(root), run_id: process.env.LAYER_RUN_ID ?? path.resolve(root),
    execution_id: process.env.LAYER_EXECUTION_ID ?? randomUUID(), ...identity};
}

function identity(value = {}) {
  return Object.fromEntries(Object.entries({dataset: value.dataset, case_id: value.case_id ?? value.sampleId ?? value.id,
    box_id: value.box_id ?? value.boxId, round: value.round, attempt: value.attempt,
    generation: value.generation, queue_ms: value.queue_ms}).filter(([, v]) => v != null));
}

export function metadataContext() { return {...base, ...context.getStore()}; }
export function withIdentity(value, fn) { return context.run({...metadataContext(), ...identity(value)}, fn); }
export function metadataEnvironment() {
  const value = metadataContext();
  return value.root ? {LAYER_METADATA_ROOT: value.root, LAYER_METADATA_CONTEXT: JSON.stringify(value)} : {};
}

async function save(root, record) {
  const dir = path.join(diagnosticsDir(root), record.kind === 'gate_wait' ? 'gates' : record.kind === 'stage' ? 'stages' : 'requests');
  await mkdir(dir, {recursive: true});
  const file = path.join(dir, record.record_id + '.json'), temporary = file + '.' + randomUUID() + '.tmp';
  await writeFile(temporary, JSON.stringify(record) + '\n');
  await rename(temporary, file);
}

export function traceIdentity(trace) {
  const normalized = path.resolve(trace).replace(/(\/generation-\d+)\/pages\/(\d+)(?=\/|$)/, '$1/images/images/$2')
    .replace(/(\/generation-\d+\/images\/images\/\d+)\/layers\//, '$1/').replace(/(\/generation-\d+\/images\/images\/\d+)\/reviews\//, '$1/composite-review/');
  const parts = normalized.split(path.sep), planning = parts.indexOf('traces');
  const image = parts.indexOf('images', parts.findIndex(p => /^generation-\d+$/.test(p)) + 1);
  const at = planning >= 0 ? planning : image;
  const revision = parts.indexOf('revisions'), fallbackReview = parts.indexOf('graphic-fallback-review');
  const review = fallbackReview >= 0 ? fallbackReview : parts.indexOf('composite-review');
  const vector = /^vector-attempt-(\d+)$/.exec(parts.at(-1));
  const phase = parts.includes('graphic-fallback-contours') ? 'graphic_fallback_contours'
    : vector ? (revision >= 0 ? 'vector_repair' : 'vector_reconstruction')
    : fallbackReview >= 0 ? 'graphic_fallback_review' : planning >= 0 ? 'planning' : review >= 0 ? 'composite_review'
    : revision >= 0 ? 'repair_description' : 'generation_description';
  return {phase, ...(at >= 0 ? {dataset: parts[at + 1], case_id: parts[at + 2]} : {}),
    ...(image >= 0 && /^b\d+$/.test(parts[image + 3] ?? '') ? {box_id: parts[image + 3]} : {}),
    ...(vector ? {attempt: Number(vector[1])} : {}),
    ...(revision >= 0 || review >= 0 ? {round: parts[revision + 1] === 'graphic-fallback' ? 0
      : Number(parts[(revision >= 0 ? revision : review) + 1]?.replace('round-', ''))} : {})};
}

export async function beginRecord(kind, phase, fields = {}, fallbackRoot) {
  const current = metadataContext(), root = current.root ?? fallbackRoot;
  if (!root) return {record: {}, update: async () => {}, finish: async () => {}};
  const {root: _root, ...ids} = current, start = performance.now();
  const local = localPool.getStore(), retry = retryContext();
  const record = {schema_version: 1, ...ids, record_id: randomUUID(), kind, phase,
    status: 'running', started_at: new Date().toISOString(), finished_at: null, elapsed_ms: null,
    ...(retry && ['language_model','image_model'].includes(kind)?{model_retry:retry}:{}),
    ...(local && local.resource === fields.shared_gate?.resource ? {local_pool:local} : {}), ...fields};
  await save(root, record);
  return {record, update: async fields => {Object.assign(record, fields); await save(root, record);},
    finish: async fields => {Object.assign(record, {finished_at: new Date().toISOString(),
      elapsed_ms: Math.round(performance.now() - start)}, fields); await save(root, record);}};
}

export async function withStage(phase, fields, fn) {
  return withIdentity(fields, async () => {
    const span = await beginRecord('stage', phase, {model_calls: 0});
    return context.run({...metadataContext(), parent_id: span.record.record_id}, async () => {
      try {const value = await fn(); await span.finish({status: 'success'}); return value;}
      catch (error) {await span.finish({status: 'error', error_type: error.name}); throw error;}
    });
  });
}

export async function recoverImageRecords(runDir,{indexedOnly=false}={}) {
  const records = new Map(), visited = new Set();
  function add(row) {
    if(row.requestReused)return;
    const key = row.usageRecordId ?? row.transport?.requestId ?? JSON.stringify([row.dataset,row.id,row.boxId,row.startedAt]);
    const previous = records.get(key);
    if (previous?.finishedAt && !row.finishedAt) return;
    records.set(key,{...previous,...row});
  }
  async function walk(dir) {
    if (visited.has(dir)) return;
    visited.add(dir);
    const entries = await readdir(dir, {withFileTypes:true}).catch(error => {if(error.code==='ENOENT')return [];throw error;});
    for (const entry of entries) {
      const file = path.join(dir, entry.name);
      if (entry.isDirectory() && !['cases','fonts','node_modules','.cache','evaluation'].includes(entry.name)) await walk(file);
      else if (entry.isFile() && ['api-timing.json','api-timings.json'].includes(entry.name)) {
        const value = JSON.parse(await readFile(file,'utf8'));
        for (const row of Array.isArray(value) ? value : [value]) add(row);
      } else if (entry.isFile() && entry.name.endsWith('.json') && path.basename(dir)==='requests' && path.basename(path.dirname(dir))==='metadata') {
        const r=JSON.parse(await readFile(file,'utf8'));
        if(r.kind==='image_model'&&r.dispatched)add({usageRecordId:r.record_id,dataset:r.dataset,id:r.case_id,boxId:r.box_id,
          startedAt:r.started_at,finishedAt:r.finished_at,elapsedMs:r.elapsed_ms,networkMs:r.network_ms,
          status:r.status==='running'?'interrupted':r.status,usage:r.usage??null,model:r.model,queueMs:r.queue_ms,
          requestStartedAt:r.network_started_at,transport:{requestId:r.request_id}});
      }
    }
  }
  // 相邻轮次可能中断，逐请求文件和之前的聚合文件共同恢复；不依赖最后一轮成功收尾。
  const siblings = await readdir(path.dirname(runDir),{withFileTypes:true});
  if(indexedOnly&&metadataContext().root){
    // 已落盘的请求索引是新批次的账本；聚合文件补齐旧批次记录，不再扫描素材和 previous-run。
    for(const entry of siblings)if(entry.isDirectory()&&/^generation-\d+$/.test(entry.name)){
      let rows;
      try{rows=JSON.parse(await readFile(path.join(path.dirname(runDir),entry.name,'api-timings.json'),'utf8'));}
      catch(error){if(error.code==='ENOENT')continue;throw error;}
      for(const row of rows)add(row);
    }
    await walk(path.join(metadataContext().root,'metadata'));
    return [...records.values()];
  }
  for (const entry of siblings) if (entry.isDirectory() && /^generation-\d+$/.test(entry.name)) await walk(path.join(path.dirname(runDir),entry.name));
  await walk(runDir);
  if(metadataContext().root)await walk(path.join(metadataContext().root,'metadata'));
  return [...records.values()];
}
