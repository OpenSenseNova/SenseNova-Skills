import path from 'node:path';
import os from 'node:os';
import { randomUUID, createHash } from 'node:crypto';
import { mkdir, readFile, writeFile, rename, stat, mkdtemp, unlink, open, cp, rm } from 'node:fs/promises';
import sharp from 'sharp';
import options from './host-options.cjs';
import { executionPlan, external } from './plan.mjs';
import { renderLayer, checkGeneratedPng, vectorPatternsFile } from './render-layer.mjs';
import { vectorAsset } from './runtime/src/vector-svg.mjs';
import { deliver } from './deliver.mjs';
import { Semaphore } from './runtime/src/core.mjs';
import { PlannedFontRenderer } from './runtime/src/planned-font-renderer.mjs';

const [cmd, ...args] = process.argv.slice(2);
const a = options.hostOptions(args);
const assetJobs = a.jobs ?? Math.min(4, os.availableParallelism());
const run = path.resolve(a.run || '.');
const source = path.join(run, 'source.png');
const planFile = path.join(run, 'plan.json');
const python = process.env.TEXT_PYTHON;
const readJson = async file => JSON.parse(await readFile(file, 'utf8'));
async function atomic(file, data) {
  const temp = file + '.' + randomUUID() + '.tmp';
  await writeFile(temp, data);
  await rename(temp, file);
}
const writeJson = (file, data) => atomic(file, JSON.stringify(data, null, 2) + '\n');
async function exists(file) {
  try { return (await stat(file)).isFile(); }
  catch (e) { if (e.code !== 'ENOENT') throw e; return false; }
}

async function mapLayers(layers, limit, operation) {
  if (!layers.length) return [];
  const slots = new Semaphore(limit);
  const outcomes = await Promise.allSettled(layers.map(layer => slots.use(() => operation(layer))));
  // Wait for every active writer before releasing the lock or publishing a receipt.
  return outcomes.map(result => {
    if (result.status === 'rejected') throw result.reason;
    return result.value;
  });
}
function assetFile(layer) {
  return path.join(run, 'assets', layer.id + (layer.method === 'vector_svg' ? '.svg' : '.png'));
}

async function tasks(plan) {
  const jobs = [], scriptLayers = [];
  for (const l of plan.layers) {
    if (!external(l)) {
      scriptLayers.push({ id: l.id, method: l.method });
      continue;
    }
    if (await exists(assetFile(l))) continue;
    jobs.push({
      id: l.id, method: l.method, action: l.method === 'vector_svg' ? 'write_svg' : 'call_image_tool',
      bbox: l.bbox, prompt: l.prompt, reference: path.join(run, 'references', l.id + '.png'),
      source, destination: assetFile(l),
    });
  }
  return { scriptLayers, jobs, remaining: jobs.length };
}

async function prepare() {
  const raw = await readFile(a.plan, 'utf8');
  const img = await sharp(a.input).rotate().png().toBuffer({ resolveWithObject: true });
  const plan = executionPlan(raw, { width: img.info.width, height: img.info.height });
  await mkdir(path.dirname(run), { recursive: true });
  await mkdir(run);
  for (const dir of ['references', 'incoming', 'assets', 'renders']) await mkdir(path.join(run, dir));
  await writeFile(source, img.data);
  await mapLayers(plan.layers.filter(external), assetJobs, async l => {
    const [left, top, width, height] = l.bbox;
    await sharp(img.data).extract({ left, top, width, height }).png().toFile(path.join(run, 'references', l.id + '.png'));
  });
  await atomic(planFile, raw);
  return tasks(plan);
}

async function parseAsset(entry, layer, temp) {
  const file = typeof entry.file === 'string' && entry.file.length > 0;
  if (layer.method === 'generate') {
    if (!file || entry.svg !== undefined || entry.patterns !== undefined)
      throw Error(layer.id + ': generate expects a PNG file from the image tool.');
    const bytes = await readFile(path.resolve(path.dirname(a.batch), entry.file));
    await checkGeneratedPng(bytes, layer);
    return [[assetFile(layer), bytes]];
  }
  if (file === (entry.svg !== undefined) || (!file && typeof entry.svg !== 'string'))
    throw Error(layer.id + ': vector_svg expects one SVG source or file.');
  const svg = file ? await readFile(path.resolve(path.dirname(a.batch), entry.file), 'utf8') : entry.svg;
  const patterns = entry.patterns;
  if (patterns !== undefined && (!Array.isArray(patterns) || patterns.length > 128 || patterns.some(p =>
    !p || typeof p.target_id !== 'string' || !p.fill_pattern || Object.keys(p).some(k => !['target_id', 'fill_pattern'].includes(k)))))
    throw Error(layer.id + ': invalid vector patterns.');
  const check = path.join(temp, layer.id + '.svg');
  await writeFile(check, svg);
  const [, , width, height] = layer.bbox;
  await vectorAsset('validate', check, { width, height }, { python, output: path.join(temp, layer.id + '.checked.svg') });
  const dest = assetFile(layer);
  const recipe = vectorPatternsFile(dest, svg);
  const writes = [];
  if (patterns?.length || await exists(recipe)) writes.push([recipe, JSON.stringify(patterns ?? [])]);
  writes.push([dest, svg]);
  return writes;
}

async function importAssets(plan) {
  const entries = await readJson(a.batch);
  if (!Array.isArray(entries) || !entries.length) throw Error('Expected a nonempty array of assets.');
  const temp = await mkdtemp(path.join(os.tmpdir(), 'layer-import-'));
  const seen = new Set(), parsed = [];
  try {
    for (const entry of entries) {
      const layer = plan.layers.find(l => l.id === entry?.id);
      if (!layer || !external(layer) || seen.has(layer.id))
        throw Error('Unknown, script-rendered, or duplicate asset: ' + entry?.id);
      seen.add(layer.id);
      parsed.push(...await parseAsset(entry, layer, temp));
    }
  } finally { await rm(temp, { recursive: true, force: true }); }
  await unlink(path.join(run, 'result.json')).catch(e => { if (e.code !== 'ENOENT') throw e; });
  for (const [file, bytes] of parsed) await atomic(file, bytes);
  return tasks(plan);
}

async function renderOne(layer, dir, canvas, { fontRenderer, asset }) {
  await mkdir(dir);
  try {
    const result = await renderLayer({ layer, source, workDir: dir, canvas, asset, python, fontRenderer });
    return {
      ...result, png: path.relative(dir, result.png),
      ...(result.svg ? { svg: path.relative(dir, result.svg) } : {}),
    };
  } catch (e) { throw Error('Layer ' + layer.id + ' (' + layer.method + '): ' + e.message); }
}

// A published local render is immutable. Imports can finish while the font scripts are running.
async function localRender(plan, force = false) {
  const receipt = path.join(run, 'local.json');
  const saved = await exists(receipt) ? await readJson(receipt) : null;
  const fontsDir = path.resolve(a.fonts || process.env.FONTS_DIR || saved?.fontsDir || path.join(run, 'fonts'));
  const signature = createHash('sha256').update(process.env.LAYER_SKILL_REVISION ?? '')
    .update(await readFile(planFile)).update(await readFile(source)).digest('hex');
  if (!force && saved?.signature === signature && saved.fontsDir === fontsDir) return saved;
  const parent = path.join(run, 'local');
  await mkdir(parent, { recursive: true });
  const dir = await mkdtemp(path.join(parent, 'render-'));
  const scriptLayers = plan.layers.filter(l => !external(l));
  const concurrency = options.layerConcurrency(scriptLayers.length, a.jobs);
  const textCount = scriptLayers.filter(l => l.method === 'text_svg').length;
  const fontRenderer = textCount
    ? new PlannedFontRenderer({
        python, fontsDir, systemFonts: true, fontConcurrency: process.env.FONT_RENDER_CONCURRENCY ?? Math.min(textCount, concurrency),
      })
    : undefined;
  const entries = await mapLayers(scriptLayers, concurrency, async l => {
    const result = await renderOne(l, path.join(dir, l.id), plan.canvas, { fontRenderer });
    return [l.id, result];
  });
  const layers = Object.fromEntries(entries);
  const local = { signature, fontsDir, directory: path.relative(run, dir), concurrency, layers };
  await writeJson(receipt, local);
  return local;
}

async function finish(plan) {
  const pending = await tasks(plan);
  if (pending.remaining) {
    process.exitCode = 2;
    return { status: 'awaiting_host_assets', ...pending };
  }
  const local = await localRender(plan);
  const revision = await mkdtemp(path.join(run, 'renders', 'render-'));
  const layers = await mapLayers(plan.layers, assetJobs, async l => {
    const dir = path.join(revision, l.id);
    let result;
    if (external(l)) {
      result = await renderOne(l, dir, plan.canvas, { asset: assetFile(l) });
    } else {
      await cp(path.join(run, local.directory, l.id), dir, { recursive: true });
      result = local.layers[l.id];
    }
    return { ...l, ...result, png: path.join(dir, result.png),
      ...(result.svg ? { svg: path.join(dir, result.svg) } : {}) };
  });
  const products = await deliver({ runDir: revision, canvas: plan.canvas, layers, source, python });
  const result = { status: 'rendered', visualReview: 'pending_host_review', layers: layers.length, output: revision,
    products, sourceSha256: createHash('sha256').update(await readFile(source)).digest('hex') };
  await writeJson(path.join(run, 'result.json'), result);
  return result;
}

async function execute() {
  if (!a.run) throw Error('Pass --run DIR');
  if (cmd === 'prepare') return prepare();
  const { width, height } = await sharp(source).metadata();
  const plan = executionPlan(await readFile(planFile, 'utf8'), { width, height });
  if (cmd === 'tasks') return tasks(plan);
  if (cmd === 'render-local') {
    const local = await localRender(plan, true);
    return { status: 'script_layers_rendered', directory: path.resolve(run, local.directory), concurrency: local.concurrency,
      layers: plan.layers.filter(l => !external(l)).map(l => ({ id: l.id, method: l.method })) };
  }
  if (cmd === 'import') return importAssets(plan);
  if (cmd === 'finish') return finish(plan);
  throw Error('Use plan-prompt, prepare, render-local, tasks, import, or finish');
}
async function main() {
  if (!a.run || !['import', 'finish'].includes(cmd)) return execute();
  const lock = path.join(run, '.write-lock');
  let handle;
  try { handle = await open(lock, 'wx'); }
  catch (e) {
    if (e.code === 'EEXIST') throw Error('A writer owns ' + lock + '. Wait for it, or remove the stale lock after a confirmed interruption.');
    throw e;
  }
  try { return await execute(); }
  finally { await handle.close(); await unlink(lock); }
}
try {
  console.log(cmd === 'plan-prompt'
    ? await readFile(new URL('../references/planning.md', import.meta.url), 'utf8')
    : JSON.stringify(await main(), null, 2));
}
catch (error) { console.error(JSON.stringify({ status: 'error', error: error.message })); process.exitCode = 1; }
