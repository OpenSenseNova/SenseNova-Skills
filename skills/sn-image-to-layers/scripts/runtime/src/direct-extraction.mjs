import {losslessPng} from './lossless-png.mjs';
import sharp from 'sharp';
import {isBackgroundTarget} from './output-policy.mjs';

export const DIRECT_EXTRACTION_VERSION = 3;
const clamp = x => Math.max(0, Math.min(1, x));
const distance = (a, b) => Math.hypot(...a.map((v, c) => v - b[c]));
const maxError = (a, b) => Math.max(...a.map((v, c) => Math.abs(v - b[c])));
const median = values => values.sort((a, b) => a - b)[Math.floor(values.length / 2)];

// A simple background is not limited to a single RGB triplet.  A low-frequency
// gradient is still identifiable from the crop border, provided the border is
// mostly background and the fitted model has a small residual.  The affine
// model fits the selected matting operation. Its residuals are diagnostics;
// execution keeps the planning route regardless of diagnostic residuals.
function solve3(rows, values, weights = null) {
  const matrix = Array.from({length: 3}, () => [0, 0, 0, 0]);
  for (let i = 0; i < rows.length; i++) {
    const w = weights?.[i] ?? 1, row = rows[i];
    for (let a = 0; a < 3; a++) {
      for (let b = 0; b < 3; b++) matrix[a][b] += w * row[a] * row[b];
      matrix[a][3] += w * row[a] * values[i];
    }
  }
  for (let col = 0; col < 3; col++) {
    let pivot = col;
    for (let row = col + 1; row < 3; row++) if (Math.abs(matrix[row][col]) > Math.abs(matrix[pivot][col])) pivot = row;
    if (Math.abs(matrix[pivot][col]) < 1e-8) return null;
    [matrix[col], matrix[pivot]] = [matrix[pivot], matrix[col]];
    const scale = matrix[col][col];
    for (let j = col; j < 4; j++) matrix[col][j] /= scale;
    for (let row = 0; row < 3; row++) {
      if (row === col) continue;
      const factor = matrix[row][col];
      for (let j = col; j < 4; j++) matrix[row][j] -= factor * matrix[col][j];
    }
  }
  return matrix.map(row => row[3]);
}

function fitAffine(samples, width, height) {
  if (samples.length < 12) return null;
  const rows = samples.map(({x, y}) => [1, width > 1 ? x / (width - 1) : 0, height > 1 ? y / (height - 1) : 0]);
  const values = [0, 1, 2].map(channel => samples.map(sample => sample.pixel[channel]));
  let coefficients = values.map(channel => solve3(rows, channel));
  if (coefficients.some(value => !value)) return null;
  for (let iteration = 0; iteration < 3; iteration++) {
    const residuals = samples.map((sample, i) => Math.max(...[0, 1, 2].map(channel =>
      Math.abs(sample.pixel[channel] - rows[i].reduce((sum, value, j) => sum + value * coefficients[channel][j], 0)))));
    const scale = Math.max(2, median([...residuals].sort((a, b) => a - b)) * 1.5);
    const weights = residuals.map(residual => 1 / (1 + Math.max(0, residual - scale) / scale));
    coefficients = values.map(channel => solve3(rows, channel, weights));
    if (coefficients.some(value => !value)) return null;
  }
  const predict = (x, y) => {
    const row = [1, width > 1 ? x / (width - 1) : 0, height > 1 ? y / (height - 1) : 0];
    return coefficients.map(channel => Math.max(0, Math.min(255, row.reduce((sum, value, i) => sum + value * channel[i], 0))));
  };
  const residuals = samples.map(sample => maxError(sample.pixel, predict(sample.x, sample.y))).sort((a, b) => a - b);
  return {type: 'affine', predict, medianResidual: median([...residuals]), p90Residual: residuals[Math.floor(residuals.length * .9)] ?? residuals.at(-1)};
}

// These are ALL other foreground rectangles, including lower-z and small
// intersections. They are visual review candidates, never proof of occlusion.
export function extractionOverlaps(target, boxes) {
  return boxes.filter(b => b.id !== target.id && !isBackgroundTarget(b)
    && Math.min(b.bbox[2], target.bbox[2]) > Math.max(b.bbox[0], target.bbox[0])
    && Math.min(b.bbox[3], target.bbox[3]) > Math.max(b.bbox[1], target.bbox[1]))
    .map(({id, kind, label, bbox, z_index}) => ({id, kind, label, bbox, z_index}));
}

function clusters(pixels) {
  const bins = new Map();
  for (const p of pixels) {
    const key = p.map(v => Math.floor(v / 8)).join(',');
    if (!bins.has(key)) bins.set(key, []);
    bins.get(key).push(p);
  }
  return [...bins.values()].map(points => ({count: points.length,
    color: [0, 1, 2].map(c => median(points.map(p => p[c])))}));
}

function fit(pixel, foreground, background) {
  const vector = foreground.map((v, c) => v - background[c]);
  const denominator = vector.reduce((s, v) => s + v * v, 0);
  if (!denominator) return {alpha: 0, error: Infinity};
  const alpha = clamp(vector.reduce((s, v, c) => s + v * (pixel[c] - background[c]), 0) / denominator);
  return {alpha, error: maxError(pixel, vector.map((v, c) => background[c] + alpha * v))};
}

/**
 * Conservative simple-background matting, NOT a universal cutout algorithm.
 * Estimate a uniform or low-frequency background and a small palette of opaque
 * foreground colours. Fit I = a F + (1-a) B in stored RGB, then unmix the old
 * background from edge RGB. Planning supplies the operation; the composed result receives visual review.
 */
export async function extractPlannedMatting(input) {
  const {data, info} = await sharp(input).ensureAlpha().raw().toBuffer({resolveWithObject: true});
  const {width, height} = info;
  const report = {version: DIRECT_EXTRACTION_VERSION, eligible: false,
    method: 'simple-background-palette-unmatte', colorSpace: 'stored-srgb', width, height};

  const pixels = [], border = [];
  for (let y = 0; y < height; y++) for (let x = 0; x < width; x++) {
    const offset = (y * width + x) * 4;
    if (data[offset + 3] !== 255) {
      return {report: {...report, eligible:true, approvalSource:'planning', executionStatus:'completed',
        sourceAlphaReused:true, diagnosticsOnly:true, reason:'planned_matting_completed'},
        image:await sharp(input).ensureAlpha().png(losslessPng).toBuffer()};
    }
    const pixel = [...data.subarray(offset, offset + 3)];
    pixels.push(pixel);
    if (x === 0 || y === 0 || x === width - 1 || y === height - 1) border.push({x, y, pixel});
  }
  const borderPixels = border.map(sample => sample.pixel);
  const dominant = clusters(borderPixels).sort((a, b) => b.count - a.count)[0].color;
  const uniformBackgroundPixels = border.filter(sample => maxError(sample.pixel, dominant) <= 6);
  const uniformBackground = [0, 1, 2].map(c => median(uniformBackgroundPixels.map(p => p.pixel[c])));
  const uniformMatches = p => maxError(p, uniformBackground) <= 3;
  const uniformBorderFraction = border.filter(p => uniformMatches(p.pixel)).length / border.length;
  const sides = [
    border.filter(p => p.y === 0), border.filter(p => p.y === height - 1),
    border.filter(p => p.x === 0), border.filter(p => p.x === width - 1),
  ];
  const uniformSideFractions = sides.map(side => side.filter(sample => uniformMatches(sample.pixel)).length / Math.max(1, side.length));
  let backgroundAt, background, backgroundKind = 'uniform', backgroundTolerance = 3;
  if (uniformBorderFraction >= 0.65 && Math.min(...uniformSideFractions) >= 0.25) {
    background = uniformBackground;
    backgroundAt = () => background;
    report.borderBackgroundFraction = uniformBorderFraction;
    report.sideBackgroundFractions = uniformSideFractions;
  } else {
    const affine = fitAffine(border, width, height);

    if (affine) {
      backgroundKind = 'smooth';
      backgroundTolerance = 7;
      backgroundAt = (x, y) => affine.predict(x, y);
      background = affine.predict(Math.floor((width - 1) / 2), Math.floor((height - 1) / 2));
      report.backgroundFit = {medianResidual: affine.medianResidual, p90Residual: affine.p90Residual};
    } else {
      background = uniformBackground;
      backgroundAt = () => background;
    }
  }
  report.background = background;
  report.backgroundModel = backgroundKind;
  const matchesBackground = (p, x = 0, y = 0) => maxError(p, backgroundAt(x, y)) <= backgroundTolerance;
  report.borderBackgroundFraction = report.borderBackgroundFraction ?? border.filter(sample => matchesBackground(sample.pixel, sample.x, sample.y)).length / border.length;
  report.sideBackgroundFractions = report.sideBackgroundFractions ?? sides.map(side => side.filter(sample => matchesBackground(sample.pixel, sample.x, sample.y)).length / Math.max(1, side.length));

  const ink = pixels.filter((p, i) => !matchesBackground(p, i % width, Math.floor(i / width)));
  report.foregroundFraction = ink.length / pixels.length;

  let candidates = clusters(ink).filter(bin => bin.count >= Math.max(3, ink.length * 0.003)
    && distance(bin.color, background) >= 40).sort((a, b) => distance(b.color, background) - distance(a.color, background));
  if (!candidates.length)
    candidates = clusters(ink).sort((a,b)=>distance(b.color,background)-distance(a.color,background));
  const palette = [];
  for (const {color} of candidates) {
    if (palette.some(f => fit(color, f, background).error <= 4)) continue;
    palette.push(color);

    if (palette.length === 8) break;
  }

  report.foregroundPalette = palette;
  const output = Buffer.alloc(data.length);
  let badFits = 0, maxFitError = 0, partialPixels = 0, opaquePixels = 0;
  let sumError = 0, maxCompositeError = 0;
  for (let i = 0; i < pixels.length; i++) {
    const pixel = pixels[i], offset = i * 4;
    const x = i % width, y = Math.floor(i / width), localBackground = backgroundAt(x, y);
    if (!matchesBackground(pixel, x, y)) {
      const best = palette.map(f => fit(pixel, f, localBackground)).sort((a, b) => a.error - b.error)[0];
      maxFitError = Math.max(maxFitError, best.error);
      if (best.error > 6) badFits++;
      // Minimum feasible alpha prevents out-of-gamut RGB during unmatting.
      const lowerBound = Math.max(...pixel.map((v, c) => v > localBackground[c]
        ? (v - localBackground[c]) / (255 - localBackground[c])
        : v < localBackground[c] ? (localBackground[c] - v) / localBackground[c] : 0));
      const alphaByte = best.alpha >= 0.98 ? 255 : Math.ceil(Math.max(best.alpha, lowerBound) * 255);
      const alpha = alphaByte / 255;
      output[offset + 3] = alphaByte;
      for (let c = 0; c < 3; c++) output[offset + c] = Math.round(Math.max(0, Math.min(255,
        (pixel[c] - (1 - alpha) * localBackground[c]) / alpha)));
      if (alphaByte === 255) opaquePixels++; else partialPixels++;
    }
    const a = output[offset + 3] / 255;
    for (let c = 0; c < 3; c++) {
      const error = Math.abs(output[offset + c] * a + localBackground[c] * (1 - a) - pixel[c]);
      sumError += error; maxCompositeError = Math.max(maxCompositeError, error);
    }
  }
  report.badFitFraction = ink.length ? badFits / ink.length : 0;
  report.maxFitError = maxFitError;
  report.partialPixels = partialPixels; report.opaquePixels = opaquePixels;
  report.recomposition = {mae: sumError / (pixels.length * 3), maxChannelError: maxCompositeError};

  return {report: {...report, eligible: true,
    approvalSource:'planning', executionStatus:'completed', diagnosticsOnly:true,
    reason: 'planned_matting_completed',
    limitation: 'Assumes a uniform or low-frequency affine background and opaque palette colours with antialiased edges; not recovery of original alpha, glow or blend modes.'},
  image: await sharp(output, {raw: {width, height, channels: 4}}).png(losslessPng).toBuffer()};
}

export function validateDirectDecision(prediction, job) {
  if (isBackgroundTarget(job)||job.meta?.reconstruction?.method!=='direct_extract')
    throw Error('Direct extraction requires the planning direct_extract decision');
  if (!job.directExtraction||!job.directCandidatePath)
    throw Error('Planned direct_extract has no successful execution result');
  const operation=prediction.extraction?.operation??job.meta.recognition?.extraction?.operation;
  if (operation==='rectangular_crop') {
    if (job.directExtraction.method!=='rectangular_crop')
      throw Error('Invalid rectangular extraction result');
  } else if(operation==='contour_clip'){
    if(job.directExtraction.method!=='contour_clip')throw Error('Invalid contour extraction result');
  } else if (operation!=='simple_matting'||job.directExtraction.method!=='simple-background-palette-unmatte')
    throw Error('Extraction result does not match planned operation');
}
