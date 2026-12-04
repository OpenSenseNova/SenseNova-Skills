// The model selects exactly one executable method. Runtime checks never select
// a replacement method; a failed execution is reported against this decision.
export const METHOD_PIPELINES = Object.freeze({
  text_svg:'svg_reconstruction', background_script:'background_reconstruction',
  geometry_svg:'geometry_reconstruction', vector_svg:'geometry_reconstruction', direct_extract:'direct_extraction', generate:'segmentation',
});
export function plannedMethod(layer) {
  const method=layer?.reconstruction?.method;
  if (!Object.hasOwn(METHOD_PIPELINES,method)) throw Error('Missing or invalid planning method; run planning again');
  const allowed={background:['background_script','generate'],text:['text_svg','generate'],object:['geometry_svg','vector_svg','direct_extract','generate']};
  if (!allowed[layer.kind]?.includes(method)) throw Error(`Planning method ${method} does not match ${layer.kind}`);
  return method;
}
