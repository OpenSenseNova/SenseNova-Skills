// Content constraints are independent of visual font similarity. Inference may
// fill hidden characters, but cannot erase/reorder observed source fragments.
const compact = text => String(text ?? '').replace(/\s+/gu, '');

function fragments(value, label) {
  if (value == null) return [];
  if (!Array.isArray(value) || value.some(x => typeof x !== 'string' || !x.trim()))
    throw Error('Invalid text visible_fragments: ' + label);
  return value;
}

function preserves(content, values) {
  let cursor = 0;
  for (const value of values) {
    const fragment = compact(value), index = content.indexOf(fragment, cursor);
    if (index < 0) throw Error('Text candidate must preserve visible_fragments in reading order');
    cursor = index + fragment.length;
  }
}

export function validateTextTranscription(text, assessment, job, originalText = null) {
  if (typeof text?.content !== 'string' || !text.content.trim() || !Array.isArray(text.lines))
    throw Error('Missing text reconstruction content or lines');
  const content = compact(text.content);
  if (/\[(?:不清晰|不可辨认|unreadable|unclear)\]/iu.test(text.content))
    throw Error('Text candidate must not render uncertainty placeholders');
  if (originalText && compact(originalText.content) !== content)
    throw Error('Visual revision must preserve the recognized candidate content');
  const brief = job.reconstructionBrief ?? assessment.reconstruction_brief;
  const completion = brief?.text_completion;
  const own = fragments(text.visible_fragments, 'recognition');
  const known = fragments(completion?.visible_fragments, 'completion');
  const lines = fragments(brief?.visible_lines_crop?.flatMap(line => line.fragments ?? []), 'observed lines');
  for (const list of [own, known, lines]) preserves(content, list);
  const planned = job.meta?.text;
  if (planned && job.meta.text_legibility === 'partial')
    preserves(content, planned.split(/\[(?:不清晰|不可辨认|unreadable|unclear)\]/iu).filter(part => compact(part)));
  if (planned && (job.meta.text_legibility === 'clear'
      || (!job.meta.text_legibility && assessment.visibility === 'clear')) && compact(planned) !== content)
    throw Error('Text candidate differs from clear planned transcription');
  if (text.transcription_kind != null && !['observed', 'inferred'].includes(text.transcription_kind))
    throw Error('Invalid text transcription_kind');
  const inferred = text.transcription_kind === 'inferred' || Boolean(completion)
    || ['partial', 'unreadable', 'uncertain'].includes(job.meta?.text_legibility);
  const basis = text.inference_basis ?? completion?.inference_basis;
  if (completion?.inferred_content != null && compact(completion.inferred_content) !== content)
    throw Error('Text candidate must agree with the inferred_content in its reconstruction brief');
  return {...text, transcription_kind: inferred ? 'inferred' : 'observed',
    visible_fragments: own.length ? [...own] : known.length ? [...known] : [...lines],
    ...(inferred ? {inference_basis: basis, hidden_content_verified: false} : {})};
}
