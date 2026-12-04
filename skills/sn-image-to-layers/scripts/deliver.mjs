import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { writeFile, copyFile } from 'node:fs/promises';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import sharp from 'sharp';

export async function deliver({ runDir, canvas, layers, source, python }) {
  const preview = path.join(runDir, 'preview.png'),
    pptx = path.join(runDir, 'layers.pptx');
  const rel = (f) => path.relative(runDir, f).split(path.sep).join('/');
  const scene = { dataset: 'images', sample_id: 'page', canvas, source: 'source.png', layers: [] };
  const overlays = [];
  for (const [z, l] of layers.entries()) {
    const [x, y, width, height] = l.bbox,
      crop = { x, y, width, height };
    const left = Math.max(0, x),
      top = Math.max(0, y);
    const w = Math.min(canvas.width, x + width) - left,
      h = Math.min(canvas.height, y + height) - top;
    if (w > 0 && h > 0)
      overlays.push({
        input: await sharp(l.png)
          .extract({ left: left - x, top: top - y, width: w, height: h })
          .png()
          .toBuffer(),
        left,
        top,
      });
    const editableKind = l.fontRender?.unifiedText
      ? 'content'
      : l.fontRender?.formulas?.length
        ? 'formula'
        : ({
            text_svg: 'text',
            background_script: 'background',
            vector_svg: 'geometry',
            geometry_svg: 'geometry',
          }[l.method] ?? 'transform');
    scene.layers.push({
      boxId: l.id,
      label: l.label || l.id,
      kind: l.kind,
      z_index: l.z_index ?? z,
      crop,
      placement: crop,
      editableKind,
      editable: !!l.svg,
      quality: l.fontRender ? { fontRender: l.fontRender } : null,
      ...(l.fontRender?.formulas ? { formulaLayout: l.fontRender.formulas } : {}),
      ...(l.fontRender?.unifiedText ? { textContent: l.fontRender.unifiedText } : {}),
      image: rel(l.png),
      ...(l.svg ? { svg: rel(l.svg) } : {}),
      producer: l.method,
      ...(l.method === 'background_script'
        ? { backgroundReport: rel(path.join(path.dirname(l.svg), 'background-reconstruction.json')) }
        : {}),
    });
  }
  await sharp({ create: { ...canvas, channels: 4, background: { r: 0, g: 0, b: 0, alpha: 0 } } })
    .composite(overlays)
    .png()
    .toFile(preview);
  await copyFile(source, path.join(runDir, 'source.png'));
  await writeFile(path.join(runDir, 'scene.json'), JSON.stringify(scene, null, 2));
  await writeFile(
    path.join(runDir, 'scenes.json'),
    JSON.stringify({
      schema_version: 1,
      scenes: [{ dataset: 'images', id: 'page', manifest: 'scene.json' }],
    }),
  );
  const exporter = fileURLToPath(new URL('./runtime/src/pptx_export.py', import.meta.url));
  const { stdout } = await promisify(execFile)(
    python,
    [exporter, runDir, pptx, '--pptx-fonts', 'used'],
    { maxBuffer: 4 * 1024 * 1024 },
  );
  return { ...JSON.parse(stdout), preview, scene: path.join(runDir, 'scene.json') };
}
