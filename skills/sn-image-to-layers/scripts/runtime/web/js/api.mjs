async function request(url, options){
  const response=await fetch(url,options);
  const body=await response.json();
  if(!response.ok)throw Error(body.error||'Editor request failed');
  return body;
}

export const listPages=(url='api/pages')=>request(url);
export const loadPage=key=>request('api/pages/'+encodeURIComponent(key));
export const downloadDeck=(mode='appearance')=>fetch('api/export/pptx'+(mode==='appearance'?'':'?texture_text='+encodeURIComponent(mode)));
export const exportReport=id=>request('api/export/report?export='+encodeURIComponent(id));
function write(url,method,token,value){
  return request(url,{method,headers:{'Content-Type':'application/json','X-Editor-Token':token},body:JSON.stringify(value)});
}
const previews=new Map();
export function renderLayer(page,token,item,options={}){
  const part=options.highlightPart||null;
  const key=JSON.stringify([page,item.id,item.text,item.style,item.effects,item.parts,item.blocks,options.block,part]);
  if(!previews.has(key)){
    const value={item,inspectProperties:true,highlightPart:part,block:options.block};
    const promise=write('api/pages/'+page+'/layers/'+encodeURIComponent(item.id)+'/render','POST',token,value);
    previews.set(key,promise.catch(error=>{previews.delete(key);throw error;}));
    if(previews.size>80)previews.delete(previews.keys().next().value);
  }
  return previews.get(key);
}
export function savePage(page,token,revision,operations){
  return write('api/pages/'+page+'/draft','PUT',token,{revision,operations});
}

export const loadSource=(page,layer)=>request('api/pages/'+page+'/layers/'+encodeURIComponent(layer)+'/source');
export const previewSource=(page,layer,token,revision,source)=>write('api/pages/'+page+'/layers/'+encodeURIComponent(layer)+'/source-preview','POST',token,{revision,source});
export const clearPreviews=()=>previews.clear();

export const previewStructure=(page,layer,token,revision,operation)=>write('api/pages/'+page+'/layers/'+encodeURIComponent(layer)+'/structure-preview','POST',token,{revision,operation});
