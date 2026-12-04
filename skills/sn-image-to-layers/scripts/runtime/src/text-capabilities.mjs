export function textRenderability(value) {
  const hint=value.renderability;
  if(hint!=null&&!['supported','uncertain','unsupported'].includes(hint))throw Error('invalid_text_renderability');
  if(hint==null&&typeof value.supported!=='boolean')throw Error('invalid_text_renderability');
  return hint??(value.supported?'supported':'uncertain');
}

export function checkTextCapabilities(value) {
  const features=value.unsupported_features??[];
  const known=['stroke','shadow','gradient','non_affine_transform','inline_graphic'];
  if(!Array.isArray(features)||features.some(f=>!known.includes(f)))throw Error('invalid_unsupported_features');
  if(features.length||(value.effects&&Object.keys(value.effects).length))throw Error('unsupported_text_style');
}
