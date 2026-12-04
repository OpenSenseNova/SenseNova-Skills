import {losslessPng} from './lossless-png.mjs';
import {readFile} from 'node:fs/promises';
import {preparePatterns,hydrateTextures} from './material-fill.mjs';
import sharp from 'sharp';
import {compileGeometrySVG} from './geometry-spec.mjs';

const MAX_PIXELS=32_000_000;

/** Render validated numeric geometry into editable SVG and transparent PNG. */
export async function renderGeometryCandidate(spec, size, job={}) {
  const primitives=structuredClone(spec.primitives);
  await preparePatterns(primitives,job);
  const assets=new Map(spec.primitives.map((p,i)=>[p,primitives[i].pattern_asset]));
  const svg = compileGeometrySVG(spec, size, assets);
  const raster=await hydrateTextures(svg,job.dir,readFile);
  return {svg, image: await sharp(Buffer.from(raster), {limitInputPixels: MAX_PIXELS}).ensureAlpha().png(losslessPng).toBuffer()};
}
