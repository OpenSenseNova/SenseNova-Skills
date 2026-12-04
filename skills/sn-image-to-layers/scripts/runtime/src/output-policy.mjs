// The background plane is itself a target, not the empty space around a target.
export function isBackgroundTarget(job) {
  return (job.meta?.kind ?? job.target?.kind ?? job.kind) === 'background';
}

export function outputBackgroundFor(job) {
  return isBackgroundTarget(job) ? 'opaque' : 'transparent';
}
