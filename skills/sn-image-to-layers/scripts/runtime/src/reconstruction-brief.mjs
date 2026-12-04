export const RECONSTRUCTION_BRIEF_VERSION = 4;

const TEXT_COMPLETION_STRATEGY = '保持图1所有可见字符与残存笔画的外观、位置、大小、基线、间距、方向、原始换行和已观察行数。看得见但读不清的字形仍是可见锚点，应按形状近似复现，不能把模糊段落改写成新文章；仅对实际遮挡缺失的部分依据可见片段、词句上下文和行结构合理推测。可见内容优先于推测，不为容纳推测文字改写、移动或重排可见部分；隐藏范围为近似估计，不冒充已恢复原文，不渲染未知占位标记。文字层只保留字形，不带纸张、底色或背景雾状残留。';

const STATUSES = new Set(['ready', 'revise_bounds', 'insufficient_evidence']);
const EDGES = ['left', 'top', 'right', 'bottom'];

function object(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function nonemptyString(value, label) {
  if (typeof value !== 'string' || !value.trim())
    throw Error(`Invalid reconstruction_brief ${label}`);
  return value.trim();
}

function strings(value, label, {required = false, unique = true} = {}) {
  if (!Array.isArray(value) || (required && value.length === 0))
    throw Error(`Invalid reconstruction_brief ${label}`);
  const normalized = value.map(v => nonemptyString(v, label));
  if (unique && new Set(normalized).size !== normalized.length)
    throw Error(`Duplicate reconstruction_brief ${label}`);
  return normalized;
}

function box(value, label) {
  if (!Array.isArray(value) || value.length !== 4 || !value.every(Number.isSafeInteger)
    || value[2] <= value[0] || value[3] <= value[1])
    throw Error(`Invalid reconstruction_brief ${label}`);
  return [...value];
}

function contains(outer, inner) {
  return outer[0] <= inner[0] && outer[1] <= inner[1]
    && outer[2] >= inner[2] && outer[3] >= inner[3];
}

function textCompletion(raw, assessment, job) {
  if (job.meta?.kind !== 'text') {
    if (raw.text_completion != null) throw Error('text_completion requires a text target');
    return null;
  }
  if (assessment.visibility === 'clear') {
    if (raw.text_completion != null) throw Error('Clear text cannot request inferred text completion');
    return null;
  }
  if (!['occluded', 'uncertain'].includes(assessment.visibility) && raw.text_completion == null) return null;
  const value = raw.text_completion;
  if (value == null) return {policy: 'infer_hidden_preserve_visible', visible_fragments: [],
    inferred_content: null, inference_basis: TEXT_COMPLETION_STRATEGY, certainty: 'approximate'};
  if (!object(value) || value.policy !== 'infer_hidden_preserve_visible' || value.certainty !== 'approximate')
    throw Error('Invalid reconstruction_brief text_completion policy');
  const fragments = strings(value.visible_fragments, 'text_completion visible_fragments', {unique: false});
  const inferred = value.inferred_content === null ? null
    : nonemptyString(value.inferred_content, 'text_completion inferred_content');
  // A proposed complete reading may add missing content, never contradict the
  // observed substrings or change their reading order to make that guess fit.
  if (inferred !== null) {
    const compact = text => text.replace(/\s+/gu, '');
    const content = compact(inferred);
    let cursor = 0;
    for (const fragment of fragments) {
      const known = compact(fragment), index = content.indexOf(known, cursor);
      if (index < 0) throw Error('Inferred text must preserve visible_fragments in reading order');
      cursor = index + known.length;
    }
  }
  return {policy: value.policy, visible_fragments: fragments, inferred_content: inferred,
    inference_basis: nonemptyString(value.inference_basis, 'text_completion inference_basis'), certainty: 'approximate'};
}

function contours(value, crop, visibleBounds, required) {
  const segments = value === undefined ? [] : value;
  if (!Array.isArray(segments) || (required && segments.length === 0))
    throw Error('Invalid reconstruction_brief visible_contours_crop');
  return segments.map(segment => {
    if (!object(segment)) throw Error('Invalid reconstruction_brief visible contour segment');
    const part = nonemptyString(segment.part, 'visible contour part');
    if (!Array.isArray(segment.points) || segment.points.length < 2)
      throw Error('Invalid reconstruction_brief visible contour points');
    const points = segment.points.map(point => {
      if (!Array.isArray(point) || point.length !== 2 || !point.every(Number.isSafeInteger))
        throw Error('Invalid reconstruction_brief visible contour point');
      const [x, y] = point, originalX = x + crop.x, originalY = y + crop.y;
      // These are geometric boundary positions, so exact window/bbox edges are
      // allowed. Inferred completion space is never visible contour evidence.
      if (x < 0 || x > crop.width || y < 0 || y > crop.height
        || originalX < visibleBounds[0] || originalX > visibleBounds[2]
        || originalY < visibleBounds[1] || originalY > visibleBounds[3])
        throw Error('reconstruction_brief visible contour point is outside observed bounds');
      return [...point];
    });
    const same = (a, b) => a[0] === b[0] && a[1] === b[1];
    if (same(points[0], points.at(-1)) || points.some((p, i) => i > 0 && same(p, points[i - 1])))
      throw Error('reconstruction_brief visible contours must be open, nondegenerate segments');
    return {part, points};
  });
}

export function validatePageContours(value, crop, visibleBounds) {
  if (!Array.isArray(value)) throw Error('Invalid visible_contours');
  const local = value.map(segment => ({...segment, points: Array.isArray(segment?.points)
    ? segment.points.map(point => Array.isArray(point) && point.length === 2 && point.every(Number.isSafeInteger)
      ? [point[0] - crop.x, point[1] - crop.y] : point) : segment?.points}));
  return contours(local, crop, visibleBounds, true).map(segment => ({...segment,
    points: segment.points.map(([x, y]) => [x + crop.x, y + crop.y])}));
}

export function applyFallbackContours(assessment, job, observation) {
  if (!observation) return assessment;
  const frame = {...job, crop: job.reconstructionBrief?.assessment_crop ?? job.crop};
  if (observation.version !== 1 || ['x','y','width','height'].some(key => observation.crop?.[key] !== frame.crop[key])
    || JSON.stringify(observation.bbox) !== JSON.stringify(frame.meta.bbox))
    throw Error('Graphic fallback contour frame mismatch');
  const value = validatePageContours(observation.visible_contours, frame.crop, frame.meta.bbox);
  const raw = assessment?.reconstruction_brief ?? job.reconstructionBrief;
  const updated = {...assessment, reconstruction_brief: {...raw,
    visible_contours_crop: value.map(segment => ({...segment,
      points: segment.points.map(([x, y]) => [x - frame.crop.x, y - frame.crop.y])}))}};
  validateReconstructionBrief(updated, frame, {required: true, requireContours: true});
  return updated;
}

function visibleLines(value, crop, kind) {
  if (kind !== 'text') {
    if (value !== undefined) throw Error('visible_lines_crop requires a text target');
    return null;
  }
  const lines = value === undefined ? [] : value;
  if (!Array.isArray(lines))
    throw Error('Invalid reconstruction_brief visible_lines_crop');
  return lines.map(line => {
    if (!object(line)) throw Error('Invalid reconstruction_brief visible line');
    const bbox = box(line.bbox, 'visible line bbox');
    if (!contains([0, 0, crop.width, crop.height], bbox))
      throw Error('reconstruction_brief visible line bbox is outside assessment crop');
    const fragments = strings(line.fragments, 'visible line fragments', {unique: false});
    // Preserve model-declared reading order. Column and rotated layouts need
    // not have increasing y, and an unreadable observed line still has a band.
    return {bbox, fragments};
  });
}

/**
 * Validate assessment coordinates before they can change an output window.
 * The returned completion_bounds use ORIGINAL native-pixel xyxy coordinates;
 * completion_bbox_crop remains relative to the recorded assessment_crop.
 * Anchors and inferences are model evidence, never verified source truth.
 */
export function validateReconstructionBrief(assessment, job, {required = false, requireContours = false} = {}) {
  const raw = assessment?.reconstruction_brief;
  if (raw == null) {
    if (required || requireContours) throw Error('Missing reconstruction_brief for generated occluded/uncertain target');
    return null;
  }
  if (!object(raw) || !STATUSES.has(raw.status)) throw Error('Invalid reconstruction_brief status');
  const visibleAnchors = strings(raw.visible_anchors, 'visible_anchors', {required: true});
  const hiddenParts = strings(raw.hidden_parts, 'hidden_parts');
  let strategy = nonemptyString(raw.completion_strategy, 'completion_strategy');
  const uncertainties = strings(raw.uncertainties, 'uncertainties', {required: raw.status === 'insufficient_evidence'});
  const sourceClipEdges = strings(raw.source_clip_edges, 'source_clip_edges');
  if (sourceClipEdges.some(e => !EDGES.includes(e))) throw Error('Invalid reconstruction_brief source_clip_edges');

  const {width, height} = job.canvas ?? {};
  const {x, y, width: cropWidth, height: cropHeight} = job.crop ?? {};
  if (![width, height, x, y, cropWidth, cropHeight].every(Number.isSafeInteger)
    || width <= 0 || height <= 0 || cropWidth <= 0 || cropHeight <= 0)
    throw Error('Invalid reconstruction_brief source geometry');
  const canvasBounds = [0, 0, width, height];
  const cropBounds = [x, y, x + cropWidth, y + cropHeight];
  const visibleBounds = box(job.meta?.bbox, 'visible source bounds');
  if (!contains(canvasBounds, cropBounds) || !contains(canvasBounds, visibleBounds))
    throw Error('Reconstruction source geometry exceeds original canvas');
  const text = textCompletion(raw, assessment, job);
  let status = raw.status, completionValue = raw.completion_bbox_crop;
  let textResolution = null;
  if (text) {
    const recorded = raw.text_completion_resolution;
    if (recorded != null && (!object(recorded) || !STATUSES.has(recorded.original_status)
      || !['planning_window_estimate', 'assessment_estimate'].includes(recorded.bounds_source)))
      throw Error('Invalid reconstruction_brief text_completion_resolution');
    textResolution = {original_status: recorded?.original_status ?? raw.status,
      bounds_source: recorded?.bounds_source ?? (completionValue === null ? 'planning_window_estimate' : 'assessment_estimate')};
    if (raw.status === 'insufficient_evidence') {
      // Unknown hidden wording is permitted inference, not a terminal failure.
      // Keep the source assessment intact; this records a policy resolution.
      // The existing window is an explicit estimate, never a verified text end.
      if (completionValue === null) completionValue = [0, 0, cropWidth, cropHeight];
      const proposed = box(completionValue, 'completion_bbox_crop').map((v, i) => v + (i % 2 ? y : x));
      status = contains(cropBounds, proposed) ? 'ready' : 'revise_bounds';
      strategy = TEXT_COMPLETION_STRATEGY;
    }
  }
  const visibleContoursCrop = contours(raw.visible_contours_crop,
    {x, y, width: cropWidth, height: cropHeight}, visibleBounds,
    requireContours && status !== 'insufficient_evidence');
  const visibleContours = visibleContoursCrop.map(segment => ({part: segment.part,
    points: segment.points.map(([px, py]) => [px + x, py + y])}));
  const visibleLinesCrop = visibleLines(raw.visible_lines_crop,
    {width: cropWidth, height: cropHeight}, job.meta?.kind);
  const lines = visibleLinesCrop?.map(line => ({
    bbox: line.bbox.map((value, index) => value + (index % 2 ? y : x)),
    fragments: [...line.fragments],
  }));
  // Clipping is a property of the source canvas, not a locally tight crop.
  for (const edge of sourceClipEdges) {
    const index = EDGES.indexOf(edge);
    if (visibleBounds[index] !== canvasBounds[index])
      throw Error(`reconstruction_brief source_clip_edges ${edge} does not touch original canvas`);
  }

  let completionCrop = null, completionBounds = null;
  if (completionValue === null) {
    if (status !== 'insufficient_evidence')
      throw Error('Ready or revised reconstruction_brief requires completion_bbox_crop');
  } else {
    completionCrop = box(completionValue, 'completion_bbox_crop');
    completionBounds = completionCrop.map((value, index) => value + (index % 2 ? y : x));
    if (!completionBounds.every(Number.isSafeInteger) || !contains(canvasBounds, completionBounds))
      throw Error('reconstruction_brief completion bounds exceed original canvas');
    if (!contains(completionBounds, visibleBounds))
      throw Error('reconstruction_brief completion bounds must contain visible source bounds');
    const needsLargerCrop = !contains(cropBounds, completionBounds);
    if (status === 'ready' && needsLargerCrop)
      throw Error('reconstruction_brief ready bounds exceed assessment crop; use revise_bounds');
    if (status === 'revise_bounds' && !needsLargerCrop)
      throw Error('reconstruction_brief revise_bounds must expand the assessment crop');
  }

  return {
    version: RECONSTRUCTION_BRIEF_VERSION,
    status,
    visible_anchors: visibleAnchors,
    visible_contours_crop: visibleContoursCrop,
    visible_contours: visibleContours,
    ...(visibleLinesCrop ? {visible_lines_crop: visibleLinesCrop, visible_lines: lines} : {}),
    hidden_parts: hiddenParts,
    completion_strategy: strategy,
    uncertainties,
    ...(text ? {text_completion: text, text_completion_resolution: textResolution} : {}),
    completion_bbox_crop: completionCrop,
    completion_bounds: completionBounds,
    source_clip_edges: sourceClipEdges,
    assessment_crop: {x, y, width: cropWidth, height: cropHeight},
    coordinate_system: 'original_pixels_xyxy',
  };
}
