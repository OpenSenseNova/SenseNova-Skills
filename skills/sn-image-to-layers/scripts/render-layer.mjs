import path from 'node:path';
import { createHash } from 'node:crypto';
import { readFile, writeFile } from 'node:fs/promises';
import sharp from 'sharp';
import { executeExtraction } from './runtime/src/planned-extraction.mjs';
import { renderGeometryCandidate } from './runtime/src/local-reconstruction.mjs';
import { vectorAsset, renderVector } from './runtime/src/vector-svg.mjs';
import { authorPatterns, preparePatterns } from './runtime/src/material-fill.mjs';
import { backgroundSvg, validateBackgroundSpec } from './runtime/src/background-script.mjs';

export function vectorPatternsFile(svgFile, source) {
  const hash = createHash('sha256').update(source).digest('hex');
  return svgFile + '.' + hash + '.patterns.json';
}

export async function checkGeneratedPng(asset, layer) {
  const input = sharp(asset);
  const m = await input.metadata();
  const [, , width, height] = layer.bbox;
  if (m.format !== 'png' || Math.abs(m.width / m.height / (width / height) - 1) > 0.02)
    throw Error('Provide a PNG matching the reference aspect ratio (2% tolerance).');
  if (layer.kind !== 'background') {
    if (!m.hasAlpha) throw Error('Foreground PNG needs transparency.');
    const alpha = (await input.toColourspace('srgb').ensureAlpha().stats()).channels.at(-1);
    if (alpha.min === 255 || alpha.max === 0) throw Error('Foreground alpha must have visible and transparent pixels.');
  }
}

export async function renderLayer({ layer, source, workDir, canvas, asset, python, fontRenderer }) {
  const [x, y, width, height] = layer.bbox;
  const crop = layer.crop ?? { x, y, width, height };
  const png = path.join(workDir, 'layer.png'),
    svg = path.join(workDir, 'layer.svg');
  const params = layer.parameters;
  const job = {
    dir: workDir,
    sourcePath: source,
    crop,
    canvas,
    python,
    svgPath: svg,
    cropPath: path.join(workDir, 'crop.png'),
    meta: layer.meta ?? { kind: layer.kind },
    geometry: layer.geometry,
  };
  switch (layer.method) {
    case 'text_svg': {
      const fontRender = await fontRenderer.render(params, layer.assessment ?? {}, job, png);
      return { png, svg, fontRender, bbox: [job.crop.x, job.crop.y, job.crop.width, job.crop.height] };
    }
    case 'geometry_svg': {
      const result = await renderGeometryCandidate(params, crop, job);
      await writeFile(svg, result.svg);
      await writeFile(png, result.image);
      return { svg, png };
    }
    case 'vector_svg': {
      await vectorAsset('validate', asset, crop, { python, output: svg });
      const recipe = vectorPatternsFile(asset, await readFile(asset));
      const patterns = JSON.parse(await readFile(recipe, 'utf8').catch(e => {
        if (e.code !== 'ENOENT') throw e;
        return '[]';
      }));
      if (patterns?.length) {
        authorPatterns(patterns);
        await preparePatterns(patterns, job);
        const bindings = path.join(workDir, 'pattern-bindings.json');
        await writeFile(bindings, JSON.stringify(patterns));
        await vectorAsset('bind-patterns', svg, crop, { python, output: svg, response: bindings });
      }
      await renderVector(svg, png);
      if (!(await sharp(png).stats()).channels[3]?.max) throw Error('SVG rendered empty.');
      return { svg, png };
    }
    case 'background_script':
      validateBackgroundSpec(params, crop);
      await writeFile(svg, backgroundSvg(params, crop));
      await sharp(svg).png().toFile(png);
      await writeFile(
        path.join(workDir, 'background-reconstruction.json'),
        JSON.stringify({ parameters: params }),
      );
      return { svg, png };
    case 'direct_extract': {
      await sharp(source).extract({ left: x, top: y, width, height }).png().toFile(job.cropPath);
      job.meta = { ...job.meta, recognition: { ...job.meta.recognition, extraction: params } };
      await executeExtraction(job);
      const frame = job.renderWindow ?? crop;
      return { png: job.directCandidatePath, bbox: [frame.x, frame.y, frame.width, frame.height] };
    }
    case 'generate': {
      await checkGeneratedPng(asset, layer);
      await sharp(asset)
        .resize(width, height, { fit: 'contain', background: { r: 0, g: 0, b: 0, alpha: 0 } })
        .png()
        .toFile(png);
      return { png };
    }
    default:
      throw Error('Unknown method ' + layer.method);
  }
}
