import {replaceSourceText} from './source-edit-model.mjs';
import {maskEditor} from './mask-editor.mjs';
import {loadSource,previewSource,savePage} from './api.mjs';
const clone=value=>JSON.parse(JSON.stringify(value));
const codepoints=value=>Array.from(value).length;

export function sourceEditor({token,onApplied}){
 const dialog=document.createElement('dialog');dialog.className='source-dialog';
 dialog.innerHTML=`<h2>Reconstruction source</h2><p class="small-note">Preview first, then save a new version. This layer is re-laid out from the content and style here; other layers stay.</p>
 <label data-content>Content<select data-lines></select></label><label data-content>Text / LaTeX<textarea data-text rows="5" spellcheck="false"></textarea></label>
 <div data-content class="source-fields"><label>Line spacing (px)<input data-height type="number" min="1"></label><label>Selection color<input data-color type="color" value="#ff0000"></label><button data-paint>Color selected source</button></div>
 <details data-advanced><summary>Layout, path and effect parameters</summary><textarea data-json rows="12" spellcheck="false" aria-label="Source parameters"></textarea></details>
 <label data-vector hidden>SVG source<textarea data-svg rows="16" spellcheck="false"></textarea></label>
 <div data-masks></div><div class="source-preview"><img data-preview alt="New version preview" hidden></div><p data-status role="status"></p>
 <div class="export-actions"><button data-original>Restore original source</button><button data-close>Cancel</button><button data-render>Generate preview</button><button data-apply class="primary" disabled>Save this version</button></div>`;
 document.body.append(dialog);
 const $=name=>dialog.querySelector('[data-'+name+']');let context,source,original,candidate,maskInfo,index=0,busy=false;
 const message=text=>{$('status').textContent=text;};
 const invalidate=()=>{candidate=null;$('apply').disabled=true;$('preview').hidden=true;};
 const masks=maskEditor($('masks'),()=>{invalidate();json();});
 const json=()=>{$('json').value=JSON.stringify(source.document,null,2);};
 function fields(){
  const text=source.kind==='text';
  dialog.querySelectorAll('[data-content]').forEach(e=>e.hidden=!text);
  $('vector').hidden=source.kind!=='vector';$('advanced').hidden=source.kind==='vector';
  if(text){
   const rows=source.document.lines;
   index=Math.min(index,rows.length-1);
   $('lines').replaceChildren(...rows.map((row,i)=>new Option((i+1)+' · '+row.text.slice(0,36),i)));
   $('lines').value=index;
   $('text').value=rows[index].text;$('height').value=rows[index].line_height_px??'';
  }else if(source.kind==='vector')$('svg').value=source.document;
  else $('advanced').open=true;
  json();
 }
 function syncText(){
  const row=source.document.lines[index],value=$('text').value;
  if(value!==row.text){
   replaceSourceText(row,value);
   message('Source changed; previous local selections were cleared. Select a range again to set styles.');
  }
  source.document.content=source.document.lines.map(r=>r.text).join('\n');
  if($('height').value)row.line_height_px=Number($('height').value);else delete row.line_height_px;
  invalidate();json();
 }
 $('text').oninput=syncText;$('height').oninput=syncText;
 $('lines').onchange=()=>{index=Number($('lines').value);fields();};
 $('json').oninput=()=>{invalidate();try{source.document=JSON.parse($('json').value);message('Parameters changed');}catch{message('Parameters are incomplete');}};
 $('json').onchange=()=>{try{source.document=JSON.parse($('json').value);fields();masks.set(source,maskInfo);}catch(error){message('Parameters incomplete: '+error.message);}};
 $('svg').oninput=()=>{source.document=$('svg').value;invalidate();};
 $('paint').onclick=()=>{
  const box=$('text'),start=codepoints(box.value.slice(0,box.selectionStart)),end=codepoints(box.value.slice(0,box.selectionEnd));
  if(start===end){message('Select the text or formula fragment to color first.');return;}
  const row=source.document.lines[index];
  row.selection_styles??=[];
  row.selection_styles.push({id:'selection-'+crypto.randomUUID().replaceAll('-',''),start,end,text:Array.from(row.text).slice(start,end).join(''),source_text:row.text,paint:{color:$('color').value}});
  invalidate();json();message('Selection set; generate a preview.');
 };
 $('original').onclick=()=>{if(original){source=clone(original);index=0;fields();masks.set(source,maskInfo);invalidate();message('Original source loaded; preview before saving.');}};
 $('close').onclick=()=>dialog.close();
 const working=value=>{busy=value;for(const field of dialog.querySelectorAll('button,input,select,textarea'))field.disabled=value;$('apply').disabled=value||!candidate;};
 $('render').onclick=async()=>{
  if(busy)return;working(true);message('Rebuilding preview…');
  try{
   if(source.kind!=='vector')source.document=JSON.parse($('json').value);
   candidate=await previewSource(context.page,context.layer,token,context.revision,source);
   $('preview').src=candidate.image;$('preview').hidden=false;message('Preview ready. PPTX uses this version after saving.');
  }catch(error){candidate=null;message(error.message);}finally{working(false);}
 };
 $('apply').onclick=async()=>{
  if(!candidate||busy)return;working(true);
  try{await savePage(context.page,token,context.revision,[{op:'set_source',candidate:candidate.candidate}]);await onApplied(context);dialog.close();}
  catch(error){message(error.message);}finally{working(false);}
 };
 return {async open(page,layer){
  context={page,layer};candidate=null;index=0;
  const value=await loadSource(page,layer);if(!value.source)throw Error('This layer has no restorable reconstruction source');
  source=clone(value.source);original=value.original;maskInfo=value.masks;context.revision=value.revision;
  fields();masks.set(source,value.masks);invalidate();message('');working(false);dialog.showModal();
 }};
}
