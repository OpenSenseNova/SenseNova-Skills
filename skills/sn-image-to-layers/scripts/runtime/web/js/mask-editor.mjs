const loadImage=url=>new Promise((resolve,reject)=>{const image=new Image();image.onload=()=>resolve(image);image.onerror=()=>reject(Error('Mask reference failed to load'));image.src=url;});
const patterns=document=>{
 const entries=[];
 const visit=value=>{if(!value||typeof value!=='object')return;if(value.fill_pattern?.type==='sample')entries.push(value.fill_pattern);for(const [key,child] of Object.entries(value))if(key!=='fill_pattern')visit(child);};
 visit(document);return entries;
};

export function maskEditor(host,changed){
 host.innerHTML=`<details><summary>Fix extraction or material mask</summary><p data-help></p><label>Sample region<select data-region></select></label><label>Region x, y, width, height<input data-box></label><button data-load>Load region</button><div class="source-fields"><label>Brush size<input data-size type="number" value="12" min="1" max="256"></label><select data-brush><option value="0">Black region</option><option value="255">White region</option></select><button data-clear>All white</button></div><canvas data-canvas style="max-width:100%;max-height:320px;touch-action:none;border:1px solid #ccc"></canvas><button data-use>Use this mask</button><p data-status role="status"></p></details>`;
 const $=name=>host.querySelector('[data-'+name+']'),mask=document.createElement('canvas'),canvas=$('canvas');
 let source,context,photo,box,originalBox,mode,entries=[],drawing=false,last;
 function draw(){
  if(!photo)return;const ctx=canvas.getContext('2d');ctx.clearRect(0,0,canvas.width,canvas.height);ctx.drawImage(photo,...box,0,0,box[2],box[3]);
  const pixels=mask.getContext('2d').getImageData(0,0,mask.width,mask.height),overlay=document.createElement('canvas');overlay.width=mask.width;overlay.height=mask.height;
  for(let i=0;i<pixels.data.length;i+=4){pixels.data[i+3]=(255-pixels.data[i])*.65;pixels.data[i]=255;pixels.data[i+1]=40;pixels.data[i+2]=40;}
  overlay.getContext('2d').putImageData(pixels,0,0);ctx.drawImage(overlay,0,0);
 }
 async function load(){
  try{
   box=$('box').value.split(',').map(Number);if(box.length!==4||!box.every(Number.isInteger)||Math.min(...box)<0||box[2]<1||box[3]<1||box[2]*box[3]>32000000)throw Error('Enter a valid region');
   photo??=await loadImage(context.sourceImage);
   if(box[0]+box[2]>photo.width||box[1]+box[3]>photo.height)throw Error('Sample region exceeds the source image');
   mask.width=canvas.width=box[2];mask.height=canvas.height=box[3];
   const ctx=mask.getContext('2d');ctx.fillStyle='white';ctx.fillRect(0,0,mask.width,mask.height);
   const chosen=mode==='alpha'?context.alpha:context.materials.find(m=>JSON.stringify(m.source_box)===JSON.stringify(box));
   if(chosen&&JSON.stringify(chosen.source_box)===JSON.stringify(box))ctx.drawImage(await loadImage(chosen.url),0,0);
   draw();$('status').textContent='Red overlay marks the black mask region.';
  }catch(error){$('status').textContent=error.message;}
 }
 const point=event=>{const rect=canvas.getBoundingClientRect();return [(event.clientX-rect.left)*canvas.width/rect.width,(event.clientY-rect.top)*canvas.height/rect.height];};
 function brush(event){
  if(!drawing||!photo)return;
  const p=point(event),ctx=mask.getContext('2d');ctx.strokeStyle=ctx.fillStyle=$('brush').value==='0'?'black':'white';ctx.lineCap='round';ctx.lineWidth=Number($('size').value)||12;
  ctx.beginPath();ctx.moveTo(...(last??p));ctx.lineTo(...p);ctx.stroke();ctx.beginPath();ctx.arc(...p,ctx.lineWidth/2,0,Math.PI*2);ctx.fill();last=p;draw();
 }
 canvas.onpointerdown=event=>{drawing=true;last=null;canvas.setPointerCapture(event.pointerId);brush(event);};canvas.onpointermove=brush;canvas.onpointerup=canvas.onpointercancel=()=>{drawing=false;last=null;};
 $('clear').onclick=()=>{const ctx=mask.getContext('2d');ctx.fillStyle='white';ctx.fillRect(0,0,mask.width,mask.height);draw();};
 $('load').onclick=load;
 $('region').onchange=()=>{originalBox=entries[Number($('region').value)];$('box').value=originalBox.join(',');load();};
 $('use').onclick=()=>{
  if(!photo||!box)return;
  const png=mask.toDataURL('image/png').split(',')[1];source.source_sha256=context.source_sha256;
  if(mode==='alpha')source.alphaMask={png,output_bbox:[box[0],box[1],box[0]+box[2],box[1]+box[3]]};
  else{
   for(const pattern of patterns(source.document))if(JSON.stringify(pattern.source_box)===JSON.stringify(originalBox)){
    delete pattern.sampling_version;Object.assign(pattern,{source_box:[...box],material_request:{version:1}});
   }
   source.donorMasks=[...(source.donorMasks??[]).filter(m=>JSON.stringify(m.source_box)!==JSON.stringify(box)),{source_box:[...box],png}];
  }
  changed();$('status').textContent='Mask added to this revision; generate a preview.';
 };
 return {set(next,info){
  source=next;context=info;photo=null;box=null;mode=source.kind==='extraction'?'alpha':'donor';
  entries=mode==='alpha'?[context.alpha?.source_box??[source.inputCrop.x,source.inputCrop.y,source.inputCrop.width,source.inputCrop.height]]:[...new Map(patterns(source.document).map(p=>[JSON.stringify(p.source_box),p.source_box])).values()];
  host.hidden=!entries.length;
  $('region').replaceChildren(...entries.map((b,i)=>new Option(b.join(', '),i)));originalBox=entries[0];$('box').value=originalBox?.join(',')??'';
  $('help').textContent=mode==='alpha'?'Extraction mask: white keeps source pixels, black becomes transparent.':'Material donor mask: white is usable material, black needs completion. Applies to fills in this layer that share this sample box.';
  $('status').textContent='Click "Load region" to start brushing.';canvas.width=canvas.height=1;
 }};
}
