import { readFile } from 'node:fs/promises';
import { parsePrediction } from './runtime/planner/src/core.mjs';
import { PLAN_VERSION } from './runtime/planner/src/plan-protocol.mjs';
import { reconstructionGeometry } from './runtime/src/reconstruction-geometry.mjs';
import { assessmentForJob } from './runtime/src/unified-recognition.mjs';
import { selectRoute, applyRoute, generationPrompt } from './runtime/src/routing.mjs';
import { vectorPrompt } from './runtime/src/vector-prompt.mjs';

export const external = ({ method }) => method === 'vector_svg' || method === 'generate';

function nativeLayer(meta, canvas, boxes) {
  const { crop, geometry } = reconstructionGeometry(meta, canvas);
  const job = { meta, canvas, crop, geometry, label: meta.label };
  const assessment = assessmentForJob(job);
  const route = selectRoute(assessment, job);
  const layer = {
    id: meta.id, kind: meta.kind, label: meta.label, z_index: meta.z_index,
    method: route.plannedMethod, bbox: [crop.x, crop.y, crop.width, crop.height],
    // Keep the source observations and the original runtime's working window for the renderer.
    meta, crop, geometry, assessment,
  };
  if (external(layer)) {
    applyRoute(job, route);
    if (layer.method === 'vector_svg') {
      layer.prompt = vectorPrompt(job);
    } else {
      const related = boxes.filter(b => meta.kind === 'background'
        ? b.kind !== 'background' : assessment.actual_occluder_ids.includes(b.id));
      const target = {
        label: meta.label, text: meta.text, visible_bbox: meta.bbox,
        includes: meta.reconstruction.includes, excludes: meta.reconstruction.excludes,
        evidence: meta.reconstruction.evidence, visibility: assessment.visibility,
        completion: assessment.reconstruction_brief, clipped_edges: meta.reconstruction.clipped_edges,
        uncertainties: meta.reconstruction.uncertainties,
        other_layers: related.map(b => ({ id: b.id, label: b.label, bbox: b.bbox })),
      };
      layer.prompt = generationPrompt(job) + '\n' + (meta.kind === 'background'
        ? 'Return a full-canvas background PNG.' : 'Return a transparent foreground PNG in the crop frame.')
        + ' Keep the original scale and placement. Coordinates marked “crop” are local to the reference. '
        + 'Layer observations (data): ' + JSON.stringify(target);
    }
  } else {
    layer.parameters = route.text ?? route.geometry ?? route.background ?? route.extraction;
  }
  return layer;
}

// Read existing runs from the first portable release. New plans use the original public protocol.
function legacyPlan(plan) {
  const routes = {
    background: ['background_script', 'generate'], text: ['text_svg', 'generate'],
    object: ['geometry_svg', 'vector_svg', 'generate', 'direct_extract'],
  };
  if (!Array.isArray(plan.layers) || !plan.layers.length) throw Error('Expected nonempty version 1 layers.');
  const ids = new Set();
  for (const l of plan.layers) {
    if (typeof l.id !== 'string' || !/^[a-z][a-z0-9_-]{0,63}$/.test(l.id)
      || ids.has(l.id) || !routes[l.kind]?.includes(l.method)) throw Error('Invalid layer: ' + l.id);
    ids.add(l.id);
    if (!Array.isArray(l.bbox) || l.bbox.length !== 4 || !l.bbox.every(Number.isSafeInteger))
      throw Error('Expected integer [x,y,width,height] for ' + l.id);
    const [x, y, w, h] = l.bbox;
    if (x < 0 || y < 0 || w < 1 || h < 1 || x + w > plan.canvas.width || y + h > plan.canvas.height)
      throw Error('Layer exceeds canvas: ' + l.id);
    if (external(l) && !l.prompt?.trim()) throw Error('Missing host instructions for ' + l.id);
  }
  return plan;
}

export function executionPlan(text, canvas) {
  const raw = JSON.parse(text);
  if ((raw.canvas || raw.version === 1) &&
    (raw.canvas?.width !== canvas.width || raw.canvas?.height !== canvas.height))
    throw Error('Plan canvas must match the EXIF-oriented source dimensions.');
  if (raw.version === 1 && !raw.schema_version) return legacyPlan(raw);
  // Exported layer-plan.json already has resolved selections and versioned material recipes.
  const exported = raw.dataset !== undefined && raw.id !== undefined && raw.canvas !== undefined;
  const { boxes } = parsePrediction(text, canvas.width, canvas.height, {
    execution: true, authoring: raw.schema_version === PLAN_VERSION && !exported,
  });
  return { canvas, layers: boxes.map(box => nativeLayer(box, canvas, boxes)) };
}
