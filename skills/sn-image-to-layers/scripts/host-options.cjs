const { readFileSync } = require('node:fs');
const { availableParallelism } = require('node:os');
const path = require('node:path');
const { parseArgs } = require('node:util');

function hostOptions(args) {
  const names = ['input', 'plan', 'run', 'batch', 'fonts', 'jobs'];
  const { values } = parseArgs({ args, options: Object.fromEntries(names.map(k => [k, { type: 'string' }])) });
  if (values.jobs !== undefined) {
    values.jobs = Number(values.jobs);
    if (!Number.isSafeInteger(values.jobs) || values.jobs < 1) throw Error('--jobs must be a positive integer');
  }
  return values;
}

function layerConcurrency(pending, jobs) {
  return Math.min(pending, jobs ?? availableParallelism());
}

// sharp reads UV_THREADPOOL_SIZE at process startup. Size it before launching the renderer.
function geometryWorkers(command, { run, jobs }) {
  if (!['render-local', 'finish'].includes(command) || process.env.UV_THREADPOOL_SIZE !== undefined) return 0;
  if (!run) return 0;
  let plan;
  try { plan = JSON.parse(readFileSync(path.join(run, 'plan.json'), 'utf8')); }
  catch { return 0; } // The renderer reports missing or invalid plans through the normal CLI.
  const rows = plan?.boxes ?? plan?.layers;
  if (!Array.isArray(rows)) return 0;
  const geometry = rows.filter(row => (row?.reconstruction?.method ?? row?.method) === 'geometry_svg');
  return layerConcurrency(geometry.length, jobs);
}

module.exports = { hostOptions, layerConcurrency };

if (require.main === module) {
  try {
    if (Number.parseInt(process.versions.node) < 22) throw Error('Install Node.js 22+ alongside npm.');
    const [command, ...args] = process.argv.slice(2);
    const options = ['setup', 'editor'].includes(command) ? {} : hostOptions(args);
    console.log(geometryWorkers(command, options));
  } catch (error) {
    console.error(JSON.stringify({ status: 'error', error: error.message }));
    process.exitCode = 1;
  }
}
