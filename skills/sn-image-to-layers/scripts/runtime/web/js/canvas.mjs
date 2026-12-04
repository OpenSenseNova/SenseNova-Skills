import {renderLayer} from './api.mjs';

export function textSlots(svg){
  const slots=[];
  function walk(node){
    for(const child of node.childNodes){
      if(child.nodeType===Node.TEXT_NODE && (child.textContent.trim()||node.children.length===0))slots.push(child);
      else if(child.nodeType===Node.ELEMENT_NODE)walk(child);
    }
  }
  svg.querySelectorAll('text').forEach(walk);
  return slots;
}

function inline(host,source){
  const root=new DOMParser().parseFromString(source,'image/svg+xml').documentElement;
  if(root.localName!=='svg')throw Error('Invalid SVG preview');
  if(host.namespaceURI!=='http://www.w3.org/2000/svg'){
    root.setAttribute('width','100%');
    root.setAttribute('height','100%');
  }

  host.replaceChildren(document.importNode(root,true));
}

export function previewRenderer(token,notify){
  const timers=new WeakMap();
  return function preview(host,crop,item,base,page){
    if(!host)return;
    clearTimeout(timers.get(host));
    if(!crop.svg){
      let image;
      if(host.namespaceURI==='http://www.w3.org/2000/svg'){
        image=document.createElementNS(host.namespaceURI,'image');image.setAttribute('href',crop.image);
        image.setAttribute('width',crop.crop.width);image.setAttribute('height',crop.crop.height);
        image.setAttribute('preserveAspectRatio','none');
      }else{
        image=new Image();image.src=crop.image;image.alt=crop.label||'';image.draggable=false;
      }
      host.replaceChildren(image);host.dataset.preview='png';return;
    }
    const signature=JSON.stringify([page,item.id,item.text,item.style,item.effects,item.parts,item.blocks]);
    host.dataset.preview=signature;
    inline(host,crop.svg);
    const changed=JSON.stringify(item.text)!==JSON.stringify(base.text)||Object.keys(item.style||{}).length||
      Object.keys(item.effects||{}).length||Object.keys(item.parts?.styles||{}).length||Object.keys(item.blocks||{}).length;
    if(!changed)return;
    const slots=item.text?textSlots(host):[];
    slots.forEach((node,i)=>node.textContent=item.text[i]??'');
    const names={fontFamily:'font-family',fontSize:'font-size',fontWeight:'font-weight',fill:'fill',stroke:'stroke',strokeWidth:'stroke-width'};
    for(const node of host.querySelectorAll('text,tspan,path,rect,circle,ellipse,line,polygon,polyline')){
      for(const [key,value] of Object.entries(item.style||{}))node.style.setProperty(names[key],String(value));
    }
    for(const [index,override] of Object.entries(item.blocks||{})){
      for(const slot of crop.textBlocks?.[index]?.slots||[]){
        const node=slots[slot]?.parentElement;
        if(node)for(const [field,value] of Object.entries(override.style||{}))node.style.setProperty(names[field],String(value));
      }
    }
    timers.set(host,setTimeout(async()=>{
      if(!host.isConnected||host.dataset.preview!==signature)return;
      try{
        const result=await renderLayer(page,token,item);
        if(!host.isConnected||host.dataset.preview!==signature)return;
        inline(host,result.svg);
        if(result.warnings.length&&host.id==='selected-preview')notify(result.warnings.join(' '));
      }catch(error){if(host.isConnected&&host.dataset.preview===signature)notify(error.message);}
    },65));
  };
}
