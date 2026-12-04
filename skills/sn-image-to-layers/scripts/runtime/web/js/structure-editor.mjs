import {t} from './i18n.mjs';
import {loadPage,previewStructure,savePage} from './api.mjs';
export function structureEditor({token,onApplied}){
 const dialog=document.createElement('dialog');dialog.className='source-dialog';
 dialog.innerHTML=`<h2>Content and layer structure</h2><label>Action<select data-action><option value="split">Split by content unit</option><option value="group">Group selected layers</option><option value="ungroup">Ungroup</option><option value="duplicate">Duplicate as new layer</option><option value="delete">Delete selected layers</option><option value="undo_source">Revert the last source or structure revision</option></select></label><label>Group name / attribution<input data-label value="Group"></label><p>Groups keep internal text, formulas and shapes; members must be contiguous in stacking order. Reverting restores the page snapshot before that revision.</p><div data-layers></div><p data-status role="status"></p><div data-result></div><div class="export-actions"><button data-close>Cancel</button><button data-preview>Preview structure</button><button data-apply disabled>Save structure</button></div>`;
 document.body.append(dialog);const $=name=>dialog.querySelector('[data-'+name+']');let page,layer,candidate;
 const invalidate=()=>{candidate=null;$('apply').disabled=true;$('result').replaceChildren();};
 $('label').oninput=invalidate;$('action').onchange=invalidate;$('layers').onchange=invalidate;$('close').onclick=()=>dialog.close();
 $('preview').onclick=async()=>{
  for(const field of dialog.querySelectorAll('button,input,select'))field.disabled=true;
  try{
   candidate=await previewStructure(page.key,layer,token,page.revision,{action:$('action').value,label:$('label').value,layers:[...$('layers').querySelectorAll('input:checked')].map(e=>e.value)});
   $('status').textContent=t('Preview: {before} → {after} layers, {groups} groups.',{before:page.layers.length,after:candidate.layers.length,groups:candidate.groups.length});
   $('result').replaceChildren(...candidate.layers.map(l=>{const row=document.createElement('p');row.textContent=l.label+' · '+l.id;return row;}));$('apply').disabled=false;
  }catch(error){$('status').textContent=error.message;invalidate();}finally{for(const field of dialog.querySelectorAll('button,input,select'))field.disabled=false;$('apply').disabled=!candidate;}
 };
 $('apply').onclick=async()=>{
  $('apply').disabled=true;
  try{await savePage(page.key,token,page.revision,[{op:'set_source',candidate:candidate.candidate}]);await onApplied({page:page.key,layer});dialog.close();}
  catch(error){$('status').textContent=error.message;}
 };
 return {async open(key,id){page=await loadPage(key);layer=id;invalidate();$('status').textContent='';$('layers').replaceChildren(...page.layers.map(l=>{const label=document.createElement('label'),box=document.createElement('input');box.type='checkbox';box.value=l.boxId;box.checked=l.boxId===id;label.append(box,document.createTextNode(l.label||l.boxId));return label;}));dialog.showModal();}};
}
