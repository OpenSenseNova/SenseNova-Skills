const equal=(a,b)=>JSON.stringify(a)===JSON.stringify(b);
function changedFields(previous,current,visit){
  for(const field of new Set([...Object.keys(previous||{}),...Object.keys(current||{})])){
    if(!equal(previous?.[field],current?.[field]))visit(field,current?.[field]??null,!Object.hasOwn(current||{},field));
  }
}

export function operations(previous,current){
  const changes=[];
  const canvas={op:'set_canvas'};
  for(const field of ['canvasWidth','canvasHeight','background','layout']){
    if(previous[field]!==current[field])canvas[field]=current[field];
  }
  if(Object.keys(canvas).length>1)changes.push(canvas);
  const before=new Map(previous.items.map(item=>[item.id,item]));
  for(const item of current.items){
    const layer=item.id,old=before.get(layer);
    if(!old)throw Error('Unknown layer '+layer);
    const layout={op:'set_layout',layer};
    for(const field of ['x','y','width','height'])if(old[field]!==item[field])layout[field]=item[field];
    if(Object.keys(layout).length>2)changes.push(layout);
    if(old.z!==item.z)changes.push({op:'set_z',layer,z:item.z});
    for(const field of ['visible','locked','opacity']){
      if(old[field]!==item[field])changes.push({op:'set_'+field,layer,value:item[field]});
    }
    item.text?.forEach((value,slot)=>{if(old.text[slot]!==value)changes.push({op:'set_text',layer,slot,value});});
    changedFields(old.style,item.style,(field,value)=>changes.push({op:'set_style',layer,part:null,field,value}));
    for(const block of new Set([...Object.keys(old.blocks||{}),...Object.keys(item.blocks||{})])){
      if(old.blocks?.[block]?.text!==item.blocks?.[block]?.text)changes.push({op:'set_block_text',layer,block:Number(block),value:item.blocks?.[block]?.text??null,...(item.blocks?.[block]?.text===undefined?{clear:true}:{})});
      for(const group of ['style','effects']){
        changedFields(old.blocks?.[block]?.[group],item.blocks?.[block]?.[group],(field,value,clear)=>{
          changes.push({op:group==='style'?'set_style':'set_effect',layer,block:Number(block),field,value,...(clear?{clear:true}:{})});
        });
      }
    }
    changedFields(old.effects,item.effects,(field,value,clear)=>changes.push({op:'set_effect',layer,field,value,...(clear?{clear:true}:{})}));
    changedFields(old.parts?.styles,item.parts?.styles,(part,style)=>{
      if(!style){changes.push({op:'restore',layer,scope:'part',part});return;}
      changedFields(old.parts?.styles?.[part],style,(field,value)=>changes.push({op:'set_style',layer,part,field,value,svgSha256:item.parts.svgSha256}));
    });
  }
  return changes;
}
