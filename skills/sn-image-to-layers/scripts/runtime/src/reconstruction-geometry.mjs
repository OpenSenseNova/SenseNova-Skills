import {expand} from './core.mjs';

export const RECONSTRUCTION_VERSION = 14;

// A tight line crop can contain only ink/antialiasing, causing the extraction
// probe to mistake the line for its background. Keep real source context in
// the working crop without enlarging the observed or inferred target itself.
function geometryCandidateWindow(bounds, canvas) {
  const margin = 6;
  return {version: 1, policy: 'geometry_background_context', margin_px: margin,
    before: [...bounds], bounds: [Math.max(0, bounds[0] - margin), Math.max(0, bounds[1] - margin),
      Math.min(canvas.width, bounds[2] + margin), Math.min(canvas.height, bounds[3] + margin)]};
}

export function generationWorkingWindow(bounds, canvas) {
  const mx=Math.min(48,Math.max(12,Math.ceil((bounds[2]-bounds[0])*.08)));
  const my=Math.min(48,Math.max(12,Math.ceil((bounds[3]-bounds[1])*.08)));
  return {version:1,policy:'transparent_context_margin',before:[...bounds],
    bounds:[Math.max(0,bounds[0]-mx),Math.max(0,bounds[1]-my),
      Math.min(canvas.width,bounds[2]+mx),Math.min(canvas.height,bounds[3]+my)]};
}

export function reconstructionGeometry(meta, canvas, workingWindow = null) {
  const visible = meta.bbox, completion = meta.reconstruction?.completion_bbox ?? visible;
  const candidateWindow = !workingWindow && meta.kind === 'object' && meta.reconstruction?.method === 'geometry_svg'
    && Math.min(visible[2] - visible[0], visible[3] - visible[1]) <= 8
    ? geometryCandidateWindow(completion, canvas) : null;
  let output=candidateWindow?.bounds ?? completion;
  if(workingWindow){
    if(JSON.stringify(workingWindow)!==JSON.stringify(generationWorkingWindow(completion,canvas)))
      throw Error('Invalid generation working window');
    output=workingWindow.bounds;
  }
  for (const box of [visible, completion, output]) {
    if (!Array.isArray(box) || box.length !== 4 || !box.every(Number.isSafeInteger)
      || box[0] < 0 || box[1] < 0 || box[2] > canvas.width || box[3] > canvas.height
      || box[2] <= box[0] || box[3] <= box[1]) throw Error('Invalid reconstruction bounds');
  }
  if ([completion,output].some(b=>b[0]>visible[0]||b[1]>visible[1]||b[2]<visible[2]||b[3]<visible[3]))
    throw Error('Completion bounds must contain visible bounds');
  const crop = expand(output);
  crop.target_bbox = [visible[0] - output[0], visible[1] - output[1], visible[2] - visible[0], visible[3] - visible[1]];
  return {crop, geometry: {version: RECONSTRUCTION_VERSION, coordinate_system: 'original_pixels_xyxy',
    visible_bbox: [...visible], completion_bounds: meta.reconstruction?.completion_bbox ?? null,
    context_bounds: [0, 0, canvas.width, canvas.height], output_bounds: [...output],
    clipped_edges: meta.reconstruction?.clipped_edges ?? [], hidden_content_verified: false,
    ...(candidateWindow ? {candidate_window: candidateWindow} : {}),
    ...(workingWindow?{working_window:workingWindow}:{})}};
}
