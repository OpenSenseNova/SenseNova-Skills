import {textSlots} from './canvas.mjs';

export function nearestTextSlot(host,item,event){
  const slots=textSlots(host);
  let best,minimum=Infinity,next=0;
  for(const node of slots){
    const explicit=node.parentElement.closest('[data-editor-slot]')?.dataset.editorSlot;
    while(next<item.text.length&&!item.text[next])next++;
    const index=explicit===undefined?next:Number(explicit);
    next=Math.max(next,index+1);
    const range=document.createRange();range.selectNodeContents(node);
    const rect=range.getBoundingClientRect();
    const dx=Math.max(rect.left-event.clientX,0,event.clientX-rect.right);
    const dy=Math.max(rect.top-event.clientY,0,event.clientY-rect.bottom);
    const distance=dx*dx+dy*dy;
    if(distance<minimum&&index<item.text.length){minimum=distance;best={index,rect,node,distance};}
  }
  return best;
}

export function editOnCanvas(host,item,event,commit,blocks=[]){
  if(item.locked)return;
  const best=nearestTextSlot(host,item,event);
  if(!best)return;
  const {index,rect,node}=best,style=getComputedStyle(node.parentElement);
  const field=document.createElement('textarea');
  const verticalIndex=blocks.findIndex(b=>b.verticalBlock&&b.slots.includes(index));
  field.className='canvas-text-input';field.value=verticalIndex<0?item.text[index]:(item.blocks?.[verticalIndex]?.text??blocks[verticalIndex].content);
  field.setAttribute('aria-label','Canvas text fragment '+(index+1));
  Object.assign(field.style,{left:rect.left+'px',top:rect.top+'px',width:Math.max(100,rect.width+12)+'px',
    height:Math.max(44,rect.height*(field.value.split('\n').length+1))+'px',fontFamily:style.fontFamily,
    fontWeight:style.fontWeight,fontSize:Math.max(12,rect.height*.8)+'px',color:style.fill});
  function finish(save){
    field.onblur=null;field.remove();
    if(save)commit(index,field.value,verticalIndex<0?undefined:verticalIndex);
  }
  field.onkeydown=e=>{
    e.stopPropagation();
    if(e.isComposing)return;
    if(e.key==='Escape'){e.preventDefault();finish(false);}
    if((e.ctrlKey||e.metaKey)&&e.key==='Enter'){e.preventDefault();finish(true);}
    if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==='s'){finish(true);e.stopPropagation();e.preventDefault();document.getElementById('save').click();}
  };
  field.onblur=()=>finish(true);
  document.body.append(field);field.focus();field.select();
}
