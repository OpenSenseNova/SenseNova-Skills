import {writeArtifact} from './immutable-files.mjs';
import {extractContour,validateExtractionSpec} from './contour-extraction.mjs';
import {losslessPng} from './lossless-png.mjs';
import path from 'node:path';
import {writeFile} from 'node:fs/promises';
import sharp from 'sharp';
import {extractPlannedMatting} from './direct-extraction.mjs';

export async function executeExtraction(job) {
  if (job.directExtractionEnabled===false) throw Error('Planned direct_extract is disabled by configuration');
  const operation=job.meta.recognition?.extraction?.operation;
  const spec=job.meta.recognition.extraction;validateExtractionSpec(spec);
  let candidate;
  if (operation==='rectangular_crop') {
    candidate={image:await sharp(job.cropPath).ensureAlpha().png(losslessPng).toBuffer(),
      report:{eligible:true,approvalSource:'planning',executionStatus:'completed',method:'rectangular_crop',reason:'planned_complete_plane'}};
  } else if(operation==='contour_clip'){
    candidate=await extractContour(job,spec,{refine:true});
    job.renderWindow=candidate.frame;
    job.placement={x:candidate.frame.x,y:candidate.frame.y};
    await writeArtifact(path.join(job.dir,'extraction-alpha.png'),candidate.mask);
  } else if (operation==='simple_matting') candidate=await extractPlannedMatting(job.cropPath);
  else throw Error('Unknown planned extraction operation');
  job.directExtraction=candidate.report;
  await writeFile(path.join(job.dir,'direct-extraction.json'),JSON.stringify(candidate.report,null,2));
  if (!candidate.image)
    throw Error('Planned direct_extract failed: '+candidate.report.reason);
  job.directCandidatePath=path.join(job.dir,'direct-candidate.png');
  await writeArtifact(job.directCandidatePath,candidate.image);
}
