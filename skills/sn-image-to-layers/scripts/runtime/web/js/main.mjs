import {t} from './i18n.mjs';
import {structureEditor} from './structure-editor.mjs';
import {sourceEditor} from './source-editor.mjs';
import {clearPreviews,listPages,loadPage,savePage,renderLayer,downloadDeck,exportReport} from './api.mjs';
import {operations} from './ops.mjs';
import {History,LayerDraftStore} from './state.mjs';
import {TextEffectControls,showProperties,syncSwatch} from './inspector.mjs';
import {previewRenderer} from './canvas.mjs';
import {editOnCanvas,nearestTextSlot} from './text-edit.mjs';
import {loadFonts} from './fonts.mjs';

async function start(){
  const $ = id => document.getElementById(id);
  const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const clamp = (n, min, max) => Math.min(max, Math.max(min, n));
  const clone = value => JSON.parse(JSON.stringify(value));
  const states = new Map(), histories = new Map(), cameras = new Map();
  const remote=await listPages($('opening-page')?.href);
  const rows=remote.pages;
  const sampleKey = row => JSON.stringify([row.dataset, row.id]);
  const remoteSamples=new Map();
  if(remote.openPage)remoteSamples.set(sampleKey(remote.openPage),remote.openPage);
  let navigation=0;
  const preview=previewRenderer(remote.token,toast);
  let selectedType='all';
  const blockSelections=new Map();
  const readyFonts=new Set();
  const graphicSelections = new Map();
  let partPreviewURL=null, partPreviewRequest=0;
  let exporting = false, originalMode = false;
  let lastExportReport = null, exportFailureContext = null;
  const drafts = new LayerDraftStore(writeDraft, updateSaveStatus);
  let current, cropMap, state, selectedId = null, camera = {x:0,y:0,scale:1};
  let tool = 'select', spaceHeld = false, gesture = null, toastTimer;
  const applyScene=async context=>{
    const target=key(),page=await loadPage(context.page);
    remoteSamples.set(target,page);states.delete(target);histories.delete(target);readyFonts.delete(context.page);clearPreviews();
    remote.hasTextures=(await listPages()).hasTextures;$('download-textures').hidden=!remote.hasTextures;
    await chooseSample(target);select(state.items.some(i=>i.id===context.layer)?context.layer:state.items[0]?.id);
  };
  const sourceControls=sourceEditor({token:remote.token,onApplied:applyScene});
  const structureControls=structureEditor({token:remote.token,onApplied:applyScene});
  const effectControls = new TextEffectControls($('text-effect-controls'), applyTextEffect);
  const key = () => sampleKey(current);
  const selected = () => state.items.find(item => item.id === selectedId);
  const history = () => histories.get(key());
  const snapshot = () => JSON.stringify(state);
  const kindOf = (item,crop) => crop.editableKind==='formula'?'text':crop.meta?.kind==='background'||crop.pipeline==='background_reconstruction'?'background':Array.isArray(item.text)?'text':crop.editableKind==='geometry'?'geometry':'image';
  const editability = (item,crop) => crop.editableKind==='formula'?'Formula · layout editable':Array.isArray(item.text)?'Text and style editable':crop.pipeline==='geometry_reconstruction'&&crop.svg?(remote?'SVG · style editable':'SVG · layout only'):'Image · layout and opacity';
  const layoutFields = ['x','y','width','height','z'];
  const initialItem = id => initialState().items.find(item=>item.id===id);
  const layoutChanged = (item,base) => layoutFields.some(field=>item[field]!==base[field]);
  function itemChanged(item,base) {
    return layoutChanged(item,base)||['opacity','visible','locked'].some(field=>item[field]!==base[field])||JSON.stringify(item.text)!==JSON.stringify(base.text)||
      Object.keys({...item.style,...base.style}).some(field=>item.style?.[field]!==base.style?.[field])||
      JSON.stringify(item.blocks||{})!==JSON.stringify(base.blocks||{})||
      JSON.stringify(item.effects||{})!==JSON.stringify(base.effects||{})||
      JSON.stringify(item.parts||{})!==JSON.stringify(base.parts||{});
  }

  function toast(message) {
    $('toast').textContent = message; $('toast').hidden = false;
    clearTimeout(toastTimer); toastTimer = setTimeout(() => $('toast').hidden = true, 2600);
  }
  function initialState() {
    return clone(remoteSamples.get(key()).initial);
  }
  function markChanged() {
    states.set(key(), state);
    drafts.change(key(), {dataset:current.dataset, id:current.id, state});
  }
  async function writeDraft(id, draft) {
    const page=remoteSamples.get(id);
    const changes=operations(page.state,draft.state);
    if(changes.length){
      const saved=await savePage(page.key,remote.token,page.revision,changes);
      page.revision=saved.revision;
    }
    page.state=clone(draft.state);
  }
  function updateSaveStatus() {
    const dirty=drafts.dirtyCount>0;
    $('save').disabled=drafts.busy||!dirty;
    $('save').textContent=drafts.busy?'Saving…':'Save';
    $('save-status').textContent=drafts.busy?'Saving…':drafts.error?'Save failed · retry Save':dirty?(drafts.dirtyCount>1?t('{n} images unsaved',{n:drafts.dirtyCount}):'● Unsaved'):'✓ Saved';
    $('save-status').dataset.state=drafts.busy?'saving':drafts.error?'error':dirty?'unsaved':'saved';
    $('export').disabled=dirty||drafts.busy||exporting||!rows.length;
    $('export').title=dirty?'Save your changes first, then export':'Export the saved edits of all images';
  }
  async function saveDocument() {
    document.activeElement?.blur();
    if(gesture) cancelGesture();
    if(!drafts.dirtyCount||drafts.busy) return;
    try {
      await drafts.save();
      toast(drafts.dirtyCount?'Changes from this Save are saved; later edits are still unsaved':'Changes saved');
    } catch(error) {toast(error.message);}
  }
  function setPreview(host,crop,item){
    const base=remoteSamples.get(key()).initial.items.find(layer=>layer.id===item.id);
    const needsFont=(['text','formula','content'].includes(crop.editableKind))&&!readyFonts.has(current.key);
    let image=crop.screenImage||crop.fullImage||crop.image;
    if(crop.screenImage && host?.classList.contains('canvas-layer') && Math.max(item.width,item.height)*(cameras.get(key())?.scale??0)>1024)
      image=crop.fullImage;
    preview(host,{...crop,image,svg:needsFont?null:crop.svg},item,base,current.key);
  }
  function commit(before) {
    if (before === snapshot()) return;
    history().record(before);
    markChanged(); updateHistoryButtons();
  }
  function perform(change, fit = false) {
    const before = snapshot(); change(); commit(before); render(); if(fit) fitCanvas();
  }
  function restoreSnapshot(value) {
    state = JSON.parse(value); if(!state.items.some(item => item.id === selectedId)) selectedId = null;
    markChanged(); render();
  }
  function undo() {
    if(originalMode) return;
    const h = history(); if(!h.past.length || gesture) return;
    restoreSnapshot(h.undo(snapshot())); updateHistoryButtons();
  }
  function redo() {
    if(originalMode) return;
    const h = history(); if(!h.future.length || gesture) return;
    restoreSnapshot(h.redo(snapshot())); updateHistoryButtons();
  }
  function updateHistoryButtons() { $('undo').disabled = originalMode||!history().past.length; $('redo').disabled = originalMode||!history().future.length; updateControlStates(); }
  function updateControlStates() {
    const original=initialState(),base=new Map(original.items.map(item=>[item.id,item])),item=selected();
    const ordered=[...state.items].sort((a,b)=>a.z-b.z||a.id.localeCompare(b.id));
    $('original-layout').disabled=originalMode||(!state.items.some(layer=>!layer.locked&&layoutChanged(layer,base.get(layer.id)))&&
      (state.canvasWidth===original.canvasWidth&&state.canvasHeight===original.canvasHeight||state.items.every(layer=>layer.locked)));
    $('bring-front').disabled=originalMode||!item||item.locked||ordered.at(-1)?.id===item.id||Math.max(...state.items.map(i=>i.z))>=1000000;
    $('send-back').disabled=originalMode||!item||item.locked||ordered[0]?.id===item.id||Math.min(...state.items.map(i=>i.z))<=-1000000;
    $('restore-element').disabled=originalMode||!item||item.locked||!itemChanged(item,base.get(item.id));
    $('layer-search').disabled=!state.items.length;for(const button of $('type-tags').children)button.disabled=!state.items.length;
  }

  async function chooseSample(id){
    const seq=++navigation;
    const row=rows.find(row=>sampleKey(row)===id||row.id===id)||rows[0];
    const target=sampleKey(row);
    try{
      let page=remoteSamples.get(target);
      if(!page){
        page=await loadPage(row.key);
        remoteSamples.set(target,page);
      }
      if(seq!==navigation)return;
      if(gesture)cancelGesture();
      if(current)cameras.set(key(),{...camera});
      current=row;
      cropMap=new Map(page.layers.map(layer=>[layer.boxId,
        page.smallImages?.[layer.image]?{...layer,image:page.smallImages[layer.image]}:layer]));
      if(!states.has(target)){
        const initial=clone(page.state);
        states.set(target,initial);histories.set(target,new History());
        drafts.register(target,{dataset:row.dataset,id:row.id,state:initial});
      }
      const warnings=page.layers.filter(layer=>layer.warning);
      $('page-warnings').textContent=warnings.map(layer=>layer.boxId+' · '+layer.warning).join('；');
    }catch(error){
      loadMessage('Page failed to load · '+error.message,()=>chooseSample(id));return;
    }
    state = states.get(key()); selectedId = null;
    $('sample').value = key(); $('layer-search').value = ''; selectedType='all';updateTypes();
    $('source-thumb').removeAttribute('src'); $('source-link').href = current.source;
    $('source-id').textContent = current.id + ' · ' + (current.title||current.id).split(' · ')[0];
    $('source-size').textContent = current.canvas.width + ' × ' + current.canvas.height;
    const index = rows.indexOf(current); $('previous').disabled = index === 0; $('next').disabled = index === rows.length-1;
    $('previous').hidden=$('next').hidden=rows.length<2;$('sample').disabled=rows.length<2;
    $('sample-status').textContent = state.items.length ? t('{n} layers loaded',{n:state.items.length}) : current.layerCount ? 'Sub-image failed processing or validation' : 'Upstream produced no boxes';
    if(originalMode)$('source-overlay').src=current.source;
    $('empty-state').hidden = state.items.length > 0;
    $('empty-message').textContent = current.error ? 'This image has no editable layers; view the source or switch images.' : '';
    const url = new URL(location.href); url.searchParams.set('sample', key()); window.history.replaceState(null,'',url);
    render();
    if(cameras.has(key())) { camera = {...cameras.get(key())}; updateCamera(); }
    else requestAnimationFrame(fitCanvas);
    updateSaveStatus();
    const page=remoteSamples.get(target);
    $('source-thumb').src=page.sourceThumbnail||current.source;
    async function finishFonts(){
      if(seq!==navigation)return;
      loadMessage('Loading text fonts…');
      try{
        await loadFonts(page.fonts,page.fontCharacters);
        readyFonts.add(row.key);
        if(seq!==navigation)return;
        loadMessage('');
        for(const item of state.items){
          const crop=cropMap.get(item.id);
          if(['text','formula','content'].includes(crop.editableKind))setPreview(layerNode(item.id),crop,item);
        }
      }catch(error){
        if(seq===navigation)loadMessage('Fonts did not load; showing layer previews.',finishFonts);
      }
    }
    if(readyFonts.has(row.key))loadMessage('');else void finishFonts();
  }
  function loadMessage(text,retry){
    const box=$('load-message'),button=$('retry-load');
    box.firstChild.textContent=text+' ';
    box.hidden=!text;button.hidden=!retry;button.onclick=retry||null;
  }
  function render() {
    $('background').value = state.background;
    $('artboard').className = 'artboard ' + state.background;
    $('artboard').style.width = state.canvasWidth + 'px'; $('artboard').style.height = state.canvasHeight + 'px';
    $('wipe').hidden=!originalMode;
    Object.assign($('wipe').style,{width:current.canvas.width+'px',height:current.canvas.height+'px'});
    $('viewport').classList.toggle('viewing-original',originalMode);
    $('viewport').setAttribute('aria-label',originalMode?'Source comparison canvas':'Draggable element canvas');
    $('compare-original').textContent=originalMode?'Exit compare':'Compare source';
    $('compare-original').setAttribute('aria-pressed',String(originalMode));
    $('canvas-help').textContent=originalMode?'Source on the left · reconstruction on the right · drag the divider to compare':'Drag elements to move · Space + drag to pan · Wheel to pan · ⌘ / Ctrl + wheel to zoom';
    $('empty-state').hidden=originalMode||state.items.length>0;
    $('reference').style.width = current.canvas.width + 'px'; $('reference').style.height = current.canvas.height + 'px';
    $('artboard-label').textContent = t('{id} / {mode}',{id:current.id,mode:t(originalMode?'Source':'Edit result')});
    $('canvas-dimensions').textContent = state.canvasWidth + ' × ' + state.canvasHeight;
    $('canvas-status').textContent = t('{visible} / {total} layers visible · {w} × {h} source',{visible:state.items.filter(i=>i.visible).length,total:state.items.length,w:current.canvas.width,h:current.canvas.height});
    $('layer-count').textContent = state.items.length;
    const stage=$('canvas-layers');
    stage.setAttribute('width',state.canvasWidth);
    stage.setAttribute('height',state.canvasHeight);
    stage.setAttribute('viewBox','0 0 '+state.canvasWidth+' '+state.canvasHeight);
    stage.replaceChildren(...[...state.items].sort((a,b)=>a.z-b.z).map(item => {
      const crop = cropMap.get(item.id), div = document.createElementNS(stage.namespaceURI,'g');
      div.setAttribute('class','canvas-layer' + (item.locked ? ' locked' : '')); div.dataset.layerId = item.id;
      div.setAttribute('role','button'); div.setAttribute('aria-label',item.id + ' · ' + crop.label); div.setAttribute('aria-pressed',String(item.id === selectedId));
      setPreview(div,crop,item);
      styleLayer(div,item); return div;
    }));
    renderList(); renderInspector(); updateSelection(); updateHistoryButtons();
  }
  function styleLayer(div,item) {
    const layer=cropMap.get(item.id),crop=layer.crop;
    if(layer.screenImage){
      div.dataset.rasterSize=Math.max(item.width,item.height);
      refineRaster(div,cameras.get(key())?.scale??0);
    }
    div.setAttribute('transform','translate('+item.x+' '+item.y+') scale('+(item.width/crop.width)+' '+(item.height/crop.height)+')');
    div.style.opacity=String(item.opacity);
    div.style.display=item.visible?'':'none';
  }
  function layerNode(id) { return [...$('canvas-layers').children].find(node => node.dataset.layerId === id); }
  function refreshEditedPreview(item) {
    const crop=cropMap.get(item.id),node=layerNode(item.id);
    if(node) setPreview(node,crop,item);
    setPreview($('selected-preview'),crop,item);
    refreshPartPreview(item);
    renderList();
  }
  function renderList() {
    const search = $('layer-search').value.toLowerCase();
    const items = [...state.items].sort((a,b) => b.z-a.z).filter(item => {
      const c = cropMap.get(item.id); return (selectedType==='all' || selectedType===kindOf(item,c)) && (!search || (item.id+' '+c.label+' '+(item.text?.join(' ')??c.prediction?.text?.content??'')).toLowerCase().includes(search));
    });
    $('layer-list').innerHTML = items.map(item => {
      const c = cropMap.get(item.id);
      return `<div class="layer-row ${item.id===selectedId?'selected':''} ${item.visible?'':'is-hidden'}" data-id="${esc(item.id)}" role="listitem" tabindex="0" aria-label="Select layer ${esc(item.id)} ${esc(c.label)}"><img class="layer-thumb" loading="lazy" decoding="async" src="${esc(c.thumbnail||c.fullImage||c.image)}" alt=""><div class="layer-label"><strong>${esc(c.label)}</strong><small title="${esc(editability(item,c))}">${esc(item.id)} · ${esc(editability(item,c))}</small></div><button class="mini-button ${item.visible?'enabled':''}" data-action="visibility" aria-label="${item.visible?'Hide':'Show'} ${esc(item.id)}" title="${item.visible?'Hide layer':'Show layer'}">${item.visible?'◉':'○'}</button><button class="mini-button ${item.locked?'enabled':''}" data-action="lock" aria-label="${item.locked?'Unlock':'Lock'} ${esc(item.id)}" title="${item.locked?'Unlock':'Lock'}">${item.locked?'▣':'▫'}</button></div>`;
    }).join('') || '<div class="empty-list">No layers match</div>';
    for(const button of $('layer-list').querySelectorAll('button')) button.disabled=originalMode;
  }
  function select(id) {
    selectedId = id; renderList(); renderInspector(); updateSelection(); updateControlStates();
    for(const div of $('canvas-layers').children) div.setAttribute('aria-pressed',String(div.dataset.layerId===id));
  }
  function updateSelection() {
    const item = selected(); $('selection-box').hidden = originalMode || !item || !item.visible;
    $('selection-box').classList.toggle('is-locked',Boolean(item?.locked));
    if(item) {
      Object.assign($('selection-box').style, {left:item.x+'px',top:item.y+'px',width:item.width+'px',height:item.height+'px'});
      $('selection-label').textContent = t('{id}{locked} · {w} × {h}',{id:item.id,locked:item.locked?t(' · locked'):'',w:Math.round(item.width),h:Math.round(item.height)});
      for(const [id,value] of [['position-x',item.x],['position-y',item.y],['size-w',item.width],['size-h',item.height]])
        if(document.activeElement!==$(id)) $(id).value=Math.round(value*10)/10;
      $('interaction-status').textContent = originalMode?'Drag the divider to compare source and reconstruction':t('{id} · X {x} / Y {y}{locked}',{id:item.id,x:Math.round(item.x),y:Math.round(item.y),locked:item.locked?t(' · locked'):''});
    } else $('interaction-status').textContent = originalMode?'Drag the divider to compare source and reconstruction':'Click an element to start editing';
  }
  const blockKey=item=>key()+':'+item.id;
  const blockIndex=item=>blockSelections.get(blockKey(item))??0;
  function blockOverride(item){return item.blocks?.[blockIndex(item)]||{};}
  function cleanBlock(item,index){
    const block=item.blocks?.[index];
    if(!block)return;
    for(const group of ['style','effects'])if(!Object.keys(block[group]||{}).length)delete block[group];
    if(!Object.keys(block).length)delete item.blocks[index];
    if(!Object.keys(item.blocks).length)delete item.blocks;
  }
  $('text-block').onchange=()=>{
    blockSelections.set(blockKey(selected()),Number($('text-block').value));renderInspector();
  };
  function renderInspector() {
    const item = selected(); $('no-selection').hidden = !!item; $('selected-properties').hidden = !item;
    $('texture-mode-label').hidden=![...cropMap.values()].some(c=>['text','geometry','content','formula'].includes(c.editableKind));
    if(!item) {++partPreviewRequest;return;}
    const c = cropMap.get(item.id), kind=kindOf(item,c);
    $('selected-type').textContent=editability(item,c);$('selected-type').className='type-badge'+(kind==='text'?' text':'');
    $('edit-source').hidden=!c.sourceKind;$('edit-source').disabled=originalMode||item.locked;
    $('selected-box').textContent=item.id; $('selected-name').textContent=c.label;
    setPreview($('selected-preview'),c,item);
    $('layer-hint').textContent=Array.isArray(item.text)?'Text and style are editable. PPTX will try to export native text; font embedding, effect approximation and partial rasterization follow this export report; this label does not mean export was verified.':c.pipeline==='geometry_reconstruction'&&c.svg&&remote?'Fill, stroke and width are editable; path nodes are not. Parts follow the edit-scope list. Native shapes, partial images and approximation differences follow this export report. A width of 0 means no stroke.':'Only layer position, size, visibility and opacity can change; internal text and parts cannot. SVG style editing needs the online editor.';
    if(kind==='text'&&(item.x<0||item.y<0||item.x+item.width>state.canvasWidth||item.y+item.height>state.canvasHeight))
      $('layer-hint').textContent='Layer bounds exceed the page; full text is kept. Move it back or adjust the layout.'+$('layer-hint').textContent;
    $('text-editing').hidden=!Array.isArray(item.text);
    $('text-effects').hidden=!Array.isArray(item.text)||!remote;
    const index=blockIndex(item),blocks=c.textBlocks||[],block=blocks[index],override=blockOverride(item);
    const select=$('text-block');
    select.replaceChildren(...blocks.map((b,i)=>new Option((i+1)+' · '+b.slots.map(slot=>item.text[slot]).join('').slice(0,36),i)));
    select.value=String(index);select.disabled=blocks.length<2;
    const inheritedEffects={...block?.effects,values:{...block?.effects?.values,...item.effects}};
    effectControls.render(override,inheritedEffects,originalMode||item.locked);
    $('restore-text-effects').disabled=originalMode||item.locked||!Object.keys(override.effects||{}).length;
    $('geometry-editing').hidden=!(c.editableKind==='geometry'&&c.svg);
    const slots=block?.slots||[];
    $('text-runs').replaceChildren(...(block?.column||block?.verticalBlock?slots.slice(0,1):slots).map((slot,i)=>{
      const label=document.createElement('label');label.className='edit-field';label.textContent=block.slots.length>1&&!block.column&&!block.verticalBlock?t('Fragment {n}',{n:i+1}):'Content';
      const input=document.createElement('textarea');input.value=block.verticalBlock?(override.text??block.content):block.column?slots.map(idx=>item.text[idx]).join(''):item.text[slot];input.rows=2;input.disabled=originalMode||item.locked;input.setAttribute('aria-label',t('Text fragment {n}',{n:slot+1}));
      input.oninput=()=>{if(!originalMode&&!item.locked){
        const before=snapshot();
        if(block.verticalBlock){
          item.blocks??={};item.blocks[index]??={};item.blocks[index].text=input.value;
        }else if(block.column){
          const chars=Array.from(input.value);
          slots.forEach((idx,i)=>{item.text[idx]=i===slots.length-1?chars.slice(i).join(''):(chars[i]||'');});
        }else item.text[slot]=input.value;
        commit(before);refreshEditedPreview(item);
        select.selectedOptions[0].textContent=(index+1)+' · '+block.slots.map(s=>item.text[s]).join('').slice(0,36);
      }};
      label.append(input);return label;
    }));
    const properties={...(block?.properties||c.properties)};
    for(const [name,value] of Object.entries({...item.style,...override.style,...(c.editableKind==='geometry'?graphicStyle(item):{})}))
      properties[name]={status:'value',value};
    showProperties($,!!block,properties);
    const materials=c.materials||[], choice=$('material-choice');
    $('material-field').hidden=!materials.length;
    if(materials.length){
      choice.replaceChildren(new Option('Inherit source fill',''));
      for(const [i,m] of materials.entries())choice.add(new Option(t('Pattern {n} · {w} × {h}',{n:i+1,w:m.width,h:m.height}),'url(#'+m.id+')'));
      const current=materials.find(m=>String(properties.fill?.value).includes('url(#'+m.id+')'));
      choice.value=current?'url(#'+current.id+')':'';
      choice.disabled=originalMode||item.locked;
      $('material-swatch').hidden=!current;
      if(current && $('material-swatch').getAttribute('src')!==current.url)$('material-swatch').src=current.url;
      choice.onchange=()=>{
        const field=$(block?'text-fill':'shape-fill');field.value=choice.value;
        field.dispatchEvent(new Event('change'));renderInspector();
      };
    }
    for(const id of ['font-family','font-size','font-weight','text-fill','shape-fill','shape-stroke','stroke-width']){
      $(id).disabled=originalMode||item.locked;
      if($(id+'-picker'))$(id+'-picker').disabled=$(id).disabled;
    }
    renderGraphicParts(item);
    $('opacity').value = Math.round(item.opacity*100); $('opacity-value').textContent = Math.round(item.opacity*100)+'%';
    for(const id of ['position-x','position-y','size-w','size-h','opacity','keep-ratio']) $(id).disabled = originalMode||item.locked;
    updateSelection();
  }
  const partKey = item => graphicSelections.get(key()+':'+item.id)||'';
  const graphicStyle = item => partKey(item)?item.parts?.styles?.[partKey(item)]||{}:item.style;
  function renderGraphicParts(item) {
    const info=remoteSamples.get(key())?.graphicParts?.[item.id],select=$('graphic-part');
    if(!info?.items.some(p=>p.key===partKey(item)))graphicSelections.delete(key()+':'+item.id);
    select.replaceChildren(new Option('Whole layer',''));
    for(const part of info?.items||[])select.add(new Option('　'.repeat(part.depth)+part.label,part.key));
    select.value=partKey(item);select.disabled=originalMode||item.locked||!info?.items.length;
    $('restore-graphic-part').hidden=!partKey(item);
    $('restore-graphic-part').disabled=originalMode||item.locked||!Object.keys(graphicStyle(item)||{}).length;
    $('restore-all-graphic-parts').hidden=!Object.keys(item.parts?.styles||{}).length;
    $('restore-all-graphic-parts').disabled=originalMode||item.locked;
    $('graphic-part-hint').textContent=partKey(item)?'Change only the fill, stroke and width of the selected shape or group; layout still applies to the whole layer. Leave blank to inherit the source style and parent overrides; part overrides win.':'Whole-layer style is still editable; individual shapes or pure shape groups can be selected. Definitions, clipping, masks, reused references and inner path contours are not edited separately.';
    refreshPartPreview(item);
  }
  async function refreshPartPreview(item) {
    const request=++partPreviewRequest,part=partKey(item);
    $('graphic-part-preview').hidden=true;
    if(partPreviewURL){URL.revokeObjectURL(partPreviewURL);partPreviewURL=null;}
    const editable=remote&&(Array.isArray(item.text)||cropMap.get(item.id)?.editableKind==='geometry');
    $('current-style').hidden=!editable;
    $('property-values').replaceChildren();
    $('property-scope').textContent=originalMode?'Comparing with the source.':part?'Selected part or group · reading…':'Whole layer · reading…';
    if(!editable||originalMode)return;
    try {
      const result=await renderLayer(current.key,remote.token,item,{highlightPart:part,block:item.text?blockIndex(item):undefined,inspectProperties:true});
      if(request!==partPreviewRequest)return;
      showProperties($,Array.isArray(item.text),result.properties,true);
      $('property-scope').textContent=part?'Selected part or group · includes parent and part overrides':item.text?'Current text block '+(blockIndex(item)+1):'Whole layer · includes all style overrides';
      const labels={fontFamily:'Font',fontSize:'Size',fontWeight:'Weight',fill:'Fill',stroke:'Stroke',strokeWidth:'Width'};
      for(const [field,entry] of Object.entries(result.properties||{})){
        const term=document.createElement('dt'),value=document.createElement('dd');term.textContent=labels[field];
        value.textContent=entry.status==='mixed'?t('Mixed · {values}',{values:(entry.values||[]).join(' / ')}):entry.status==='unknown'?'Cannot read reliably':entry.value;
        $('property-values').append(term,value);
      }
      if(!part)return;
      partPreviewURL=URL.createObjectURL(new Blob([result.highlightSvg],{type:'image/svg+xml'}));
      $('graphic-part-image').src=partPreviewURL;$('graphic-part-preview').hidden=false;
    }catch(error){if(request===partPreviewRequest){$('property-scope').textContent='Failed to read current styles; check the preview or reselect the layer.';toast(error.message);}}
  }
  function refineRaster(node,scale) {
    const image=node.firstElementChild;
    if(image?.localName!=='image'||Number(node.dataset.rasterSize)*scale<=1024)return;
    const original=cropMap.get(node.dataset.layerId).fullImage;
    if(image.getAttribute('href')!==original)image.setAttribute('href',original);
  }
  function updateCamera() {
    $('world').style.transform = `translate(${camera.x}px, ${camera.y}px) scale(${camera.scale})`;
    $('world').style.setProperty('--inverse',String(1/camera.scale)); $('zoom-value').textContent = Math.round(camera.scale*100)+'%';
    if(cameras.get(key())?.scale!==camera.scale){
      for(const node of $('canvas-layers').querySelectorAll('[data-raster-size]'))refineRaster(node,camera.scale);
    }
    cameras.set(key(), {...camera});
    $('zoom-out').disabled=camera.scale<=.02;$('zoom-in').disabled=camera.scale>=6;$('zoom-value').disabled=Math.abs(camera.scale-1)<.0001;
  }
  function bounds() {
    const visible = state.items.filter(item => item.visible);
    const left = Math.min(0,...visible.map(i=>i.x)), top = Math.min(0,...visible.map(i=>i.y));
    const right = Math.max(state.canvasWidth,...visible.map(i=>i.x+i.width)), bottom = Math.max(state.canvasHeight,...visible.map(i=>i.y+i.height));
    return {left,top,width:right-left,height:bottom-top};
  }
  function fitCanvas() {
    const b = bounds(), rect = $('viewport').getBoundingClientRect();
    camera.scale = clamp(Math.min((rect.width-94)/b.width,(rect.height-112)/b.height),.02,3);
    camera.x = (rect.width-b.width*camera.scale)/2-b.left*camera.scale;
    camera.y = (rect.height-b.height*camera.scale)/2-b.top*camera.scale-5; updateCamera();
  }
  function zoom(next, anchor) {
    const rect = $('viewport').getBoundingClientRect(), p = anchor || {x:rect.width/2,y:rect.height/2};
    const scale = clamp(next,.02,6), ratio = scale/camera.scale;
    camera.x = p.x - (p.x-camera.x)*ratio; camera.y = p.y - (p.y-camera.y)*ratio; camera.scale = scale; updateCamera();
  }
  function setTool(value) {
    tool = value; $('select-tool').classList.toggle('active',tool==='select'); $('hand-tool').classList.toggle('active',tool==='hand');
    $('select-tool').setAttribute('aria-pressed',String(tool==='select')); $('hand-tool').setAttribute('aria-pressed',String(tool==='hand'));
    $('viewport').classList.toggle('hand',tool==='hand');
  }
  function cancelGesture() {
    if(!gesture) return;
    const old = gesture; gesture = null;
    if(old.kind!=='pan') { state=JSON.parse(old.before); states.set(key(),state); render(); }
    else { camera={...old.camera}; updateCamera(); }
    $('viewport').classList.remove('dragging-pan');
    if($('viewport').hasPointerCapture(old.pointerId)) $('viewport').releasePointerCapture(old.pointerId);
  }
  $('viewport').addEventListener('pointerdown', event => {
    if(event.button!==0 && event.button!==1) return;
    const pan = originalMode || tool==='hand' || spaceHeld || event.button===1;
    const corner=event.target.closest('.corner');
    if(!pan) {
      if(!corner) {
        const div = event.target.closest('.canvas-layer');
        if(!div) { select(null); return; }
        const id=div.dataset.layerId,blocks=cropMap.get(id).textBlocks;
        if(blocks?.length>1){
          const item=state.items.find(i=>i.id===id),hit=nearestTextSlot(div,item,event);
          if(hit?.distance===0){
            const index=blocks.findIndex(block=>block.slots.includes(hit.index));
            if(index>=0)blockSelections.set(blockKey(item),index);
          }
        }
        select(id);
      }
      if(!selected()||selected().locked) return;
      const group=!event.altKey&&remoteSamples.get(key()).groups?.find(g=>g.layers.includes(selectedId));
      if(group&&group.layers.some(id=>state.items.find(i=>i.id===id)?.locked)){toast('The group contains a locked layer');return;}
    }
    event.preventDefault(); $('viewport').focus({preventScroll:true});
    gesture = {kind:pan?'pan':corner?'resize':'move',corner:corner?.classList.contains('nw')?'nw':corner?.classList.contains('ne')?'ne':corner?.classList.contains('sw')?'sw':'se',pointerId:event.pointerId,clientX:event.clientX,clientY:event.clientY,camera:{...camera},before:snapshot(),item:pan?null:{...selected()}};
    const group=!pan&&!event.altKey&&remoteSamples.get(key()).groups?.find(g=>g.layers.includes(selectedId));
    gesture.members=group?state.items.filter(i=>group.layers.includes(i.id)).map(i=>({...i})):[];
    (event.target.closest('.canvas-layer,.corner')||$('viewport')).setPointerCapture(event.pointerId); $('viewport').classList.toggle('dragging-pan',pan);
  });
  $('viewport').addEventListener('pointermove', event => {
    if(!gesture || event.pointerId!==gesture.pointerId) return;
    const dx = event.clientX-gesture.clientX, dy = event.clientY-gesture.clientY;
    if(gesture.kind==='pan') { camera.x=gesture.camera.x+dx; camera.y=gesture.camera.y+dy; updateCamera(); }
    else {
      const item=selected(),original=gesture.item;
      if(gesture.kind==='resize') {
        const west=gesture.corner.includes('w'),north=gesture.corner.includes('n');
        let width=clamp(original.width+dx/gesture.camera.scale*(west?-1:1),1,100000);
        let height=clamp(original.height+dy/gesture.camera.scale*(north?-1:1),1,100000);
        if($('keep-ratio').checked&&!event.shiftKey) {
          const ratio=(width*original.width+height*original.height)/(original.width**2+original.height**2);
          const scale=clamp(ratio,Math.max(1/original.width,1/original.height),Math.min(100000/original.width,100000/original.height));
          width=original.width*scale;height=original.height*scale;
        }
        Object.assign(item,{width,height,x:original.x+(west?original.width-width:0),y:original.y+(north?original.height-height:0)});
      } else {
        item.x=clamp(Math.round((original.x+dx/gesture.camera.scale)*10)/10,-1000000,1000000); item.y=clamp(Math.round((original.y+dy/gesture.camera.scale)*10)/10,-1000000,1000000);
      }
      if(gesture.kind==='move')for(const member of gesture.members??[]){if(member.id===item.id)continue;const next=state.items.find(i=>i.id===member.id);next.x=member.x+item.x-original.x;next.y=member.y+item.y-original.y;styleLayer(layerNode(next.id),next);}
      styleLayer(layerNode(item.id),item); updateSelection();
    }
  });
  $('viewport').addEventListener('pointerup', event => {
    if(!gesture || event.pointerId!==gesture.pointerId) return;
    const old=gesture; gesture=null; if(old.kind!=='pan') {commit(old.before);renderInspector();}
    $('viewport').classList.remove('dragging-pan'); if($('viewport').hasPointerCapture(event.pointerId)) $('viewport').releasePointerCapture(event.pointerId);
  });
  $('viewport').addEventListener('pointercancel',cancelGesture);
  $('viewport').addEventListener('lostpointercapture',() => { if(gesture) cancelGesture(); });
  $('viewport').addEventListener('wheel',event => {
    event.preventDefault(); if(gesture) return;
    const rect=$('viewport').getBoundingClientRect();
    if(event.ctrlKey||event.metaKey) zoom(camera.scale*Math.exp(-event.deltaY*.006),{x:event.clientX-rect.left,y:event.clientY-rect.top});
    else { const unit=event.deltaMode===1?16:event.deltaMode===2?rect.height:1; camera.x-=event.deltaX*unit; camera.y-=event.deltaY*unit; updateCamera(); }
  },{passive:false});
  $('layer-list').addEventListener('click',event => {
    const row=event.target.closest('.layer-row'); if(!row) return;
    const item=state.items.find(i=>i.id===row.dataset.id), action=event.target.closest('[data-action]')?.dataset.action;
    if(action) {if(!originalMode)perform(() => { item[action==='visibility'?'visible':'locked']=!item[action==='visibility'?'visible':'locked']; });}
    else select(item.id);
  });
  $('layer-list').addEventListener('keydown',event => { if((event.key==='Enter'||event.key===' ')&&event.target.classList.contains('layer-row')) {event.preventDefault();select(event.target.dataset.id);} });
  $('layer-search').addEventListener('input',renderList); $('type-tags').onclick=event=>{
    const kind=event.target.closest('button')?.dataset.kind;
    if(!kind)return;
    selectedType=kind;
    updateTypes();renderList();
  };
  function updateTypes(){
    for(const button of $('type-tags').children){
      const kind=button.dataset.kind;button.setAttribute('aria-pressed',String(kind===selectedType));
    }
  }
  $('sample').addEventListener('change',()=>chooseSample($('sample').value));
  $('previous').onclick=()=>chooseSample(sampleKey(rows[rows.indexOf(current)-1])); $('next').onclick=()=>chooseSample(sampleKey(rows[rows.indexOf(current)+1]));
  $('select-tool').onclick=()=>setTool('select'); $('hand-tool').onclick=()=>setTool('hand');
  $('zoom-in').onclick=()=>zoom(camera.scale*1.25); $('zoom-out').onclick=()=>zoom(camera.scale/1.25); $('zoom-value').onclick=()=>zoom(1); $('fit').onclick=fitCanvas;
  $('undo').onclick=undo; $('redo').onclick=redo;
  $('background').onchange=()=>perform(()=>state.background=$('background').value);
  $('edit-structure').onclick=async()=>{try{await saveDocument();if(drafts.dirtyCount)throw Error('Save current changes first');await structureControls.open(current.key,selectedId);}catch(error){toast(error.message);}};
  $('edit-source').onclick=async()=>{try{await saveDocument();if(drafts.dirtyCount)throw Error('Save current changes first');await sourceControls.open(current.key,selectedId);}catch(error){toast(error.message);}};
  $('compare-original').onclick=()=>{if(gesture)cancelGesture();originalMode=!originalMode;if(originalMode)$('source-overlay').src=current.source;render();};
  $('original-layout').onclick=()=> { perform(()=>{
    const original=initialState(),items=new Map(original.items.map(item=>[item.id,item]));
    for(const item of state.items) if(!item.locked) for(const field of layoutFields) item[field]=items.get(item.id)[field];
    state.canvasWidth=original.canvasWidth;state.canvasHeight=original.canvasHeight;state.layout='original';
  },true);toast('Layout of unlocked layers restored; undoable'); };
  for(const [id,property] of [['position-x','x'],['position-y','y'],['size-w','width'],['size-h','height']]) {
    let startingSize;
    $(id).addEventListener('focus',()=>{if(selected())startingSize={id:selectedId,width:selected().width,height:selected().height};});
    const edit=event=>{
      const item=selected(),value=Number($(id).value);
      if(originalMode||!item||item.locked||!Number.isFinite(value)||$(id).value==='') {if(event.type==='change')updateSelection();return;}
      const before=snapshot();
      const size=property==='width'||property==='height',next=clamp(value,size?1:-1000000,size?100000:1000000);
      if(size&&$('keep-ratio').checked) {
        const other=property==='width'?'height':'width',base=startingSize?.id===item.id?startingSize:item;
        item[other]=clamp(base[other]*next/base[property],1,100000);
      }
      item[property]=next;
      commit(before);styleLayer(layerNode(item.id),item);updateSelection();
      if(event.type==='change') $(id).value=Math.round(next*10)/10;
    };
    $(id).addEventListener('input',edit);$(id).addEventListener('change',edit);
  }
  $('opacity').addEventListener('input',()=>$('opacity-value').textContent=$('opacity').value+'%');
  $('opacity').addEventListener('change',()=>{if(!originalMode&&selected()&&!selected().locked)perform(()=>selected().opacity=Number($('opacity').value)/100);});
  function arrange(front) {if(!originalMode&&selected()&&!selected().locked)perform(()=>{
    selected().z=front?Math.max(...state.items.map(item=>item.z))+1:Math.min(...state.items.map(item=>item.z))-1;
  });}
  $('bring-front').onclick=()=>arrange(true); $('send-back').onclick=()=>arrange(false);
  $('restore-element').onclick=()=> {if(!originalMode&&selected()&&!selected().locked)perform(()=>state.items[state.items.findIndex(item=>item.id===selectedId)]=clone(initialItem(selectedId)));};
  async function applyTextEffect(field,value) {
    const item=selected();if(!remote||!item||item.locked||originalMode)return;
    const before=snapshot(),sample=key(),index=blockIndex(item),draft=clone(item);
    draft.blocks??={};const block=draft.blocks[index]??={};block.effects??={};
    if(value===undefined)delete block.effects[field];else block.effects[field]=value;
    cleanBlock(draft,index);
    try {
      const result=await renderLayer(current.key,remote.token,draft);
      if(key()!==sample||selected()!==item||blockIndex(item)!==index||snapshot()!==before||item.locked||originalMode)return;
      if(draft.blocks)item.blocks=draft.blocks;else delete item.blocks;
      commit(before);renderInspector();refreshEditedPreview(item);
      if(result.warnings.length)toast(result.warnings.join(' '));
    } catch(error){toast(error.message);}
  }
  $('restore-text-effects').onclick=()=>{
    const item=selected();if(!remote||!item||item.locked||originalMode)return;
    perform(()=>{const index=blockIndex(item);if(item.blocks?.[index])delete item.blocks[index].effects;cleanBlock(item,index);});
  };
  $('graphic-part').onchange=()=>{
    const item=selected();if(!item||item.locked||originalMode)return;
    graphicSelections.set(key()+':'+item.id,$('graphic-part').value);renderInspector();
  };
  $('restore-graphic-part').onclick=()=>{
    const item=selected();if(!item||item.locked||originalMode||!partKey(item))return;
    perform(()=>{delete item.parts.styles[partKey(item)];if(!Object.keys(item.parts.styles).length)delete item.parts;});
  };
  $('restore-all-graphic-parts').onclick=()=>{
    const item=selected();if(!item||item.locked||originalMode)return;
    perform(()=>delete item.parts);
  };
  for(const [id,field] of [['font-family','fontFamily'],['font-size','fontSize'],['font-weight','fontWeight'],['text-fill','fill'],['shape-fill','fill'],['shape-stroke','stroke'],['stroke-width','strokeWidth']]) {
    const edit=event=>{
    const item=selected();if(originalMode||!item||item.locked)return;
    const raw=$(id).value.trim();
    if(raw && raw===$(id).dataset.currentValue)return;
    const tile=field==='fill'&&cropMap.get(item.id).materials?.some(m=>raw==='url(#'+m.id+')');
    const numeric=['fontSize','fontWeight','strokeWidth'].includes(field),value=numeric?Number(raw):raw;
    if(raw && ((['fill','stroke'].includes(field)&&!tile&&!/^#[\da-f]{6}$|^none$/i.test(raw)) || (numeric&&(!Number.isFinite(value)||value<(field==='strokeWidth'?0:1)||value>10000)) || (field==='fontFamily'&&(/[;{}<>\n\r]/.test(raw)||raw.length>200)))) {
      if(event.type==='change') {toast('Enter a valid style; colors use #RRGGBB or none');$(id).value=$(id).dataset.currentValue||'';}return;
    }
    const before=snapshot(),part=(id.startsWith('shape-')||id==='stroke-width')?partKey(item):'';
    let target;
    if(part){
      item.parts??={svgSha256:remoteSamples.get(key()).graphicParts[item.id].svgSha256,styles:{}};
      target=item.parts.styles[part]??={};
    }else if(item.text){
      item.blocks??={};const block=item.blocks[blockIndex(item)]??={};target=block.style??={};
    }else target=item.style??={};
    if(raw)target[field]=value;else delete target[field];
    if(item.text)cleanBlock(item,blockIndex(item));
    if(part&&!Object.keys(target).length){delete item.parts.styles[part];if(!Object.keys(item.parts.styles).length)delete item.parts;}
    $(id).dataset.currentValue=raw;
    commit(before);refreshEditedPreview(item);
    if(part)$('restore-graphic-part').disabled=!Object.keys(graphicStyle(item)).length;
    if(part)$('restore-all-graphic-parts').hidden=!Object.keys(item.parts?.styles||{}).length;
    };
    $(id).onchange=event=>{delete $(id).dataset.typing;edit(event);};
    $(id).onblur=()=>{delete $(id).dataset.typing;};
    $(id).oninput=()=>{$(id).dataset.typing='true';};
    const picker=$(id+'-picker');
    if(picker){
      $(id).oninput=()=>{
        $(id).dataset.typing='true';syncSwatch(picker,$(id).value);
        if(/^#[\da-f]{6}$/i.test($(id).value))edit({type:'input'});
      };
      picker.oninput=()=>{$(id).value=picker.value.toUpperCase();syncSwatch(picker,$(id).value);edit({type:'input'});};
    }
  }
  function downloadBlob(blob, filename) {
    const url=URL.createObjectURL(blob),link=document.createElement('a');
    link.href=url;link.download=filename;link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
  }
  function resetExportResult() {
    lastExportReport=null;exportFailureContext=null;
    for(const id of ['export-message','export-summary','export-capabilities','export-fonts']) $(id).textContent='';
    $('export-notes').replaceChildren();
    for(const id of ['download-export-report','locate-export-layer','retry-export']) $(id).hidden=true;
  }
  function showExportFailure(problem) {
    $('export-result-title').textContent='PPTX export failed';
    $('export-message').textContent=problem.error||'Export failed, please retry.';
    $('export-capabilities').textContent='Saved edits are kept; adjust and retry.';
    exportFailureContext=problem.context;
    const row=rows.find(row=>row.dataset===problem.context?.dataset&&row.id===problem.context?.sample_id);
    $('locate-export-layer').hidden=!row||!problem.context?.layer_id;
    $('retry-export').hidden=false;
    $('export-result').showModal();
  }
  async function exportDocument() {
    if(exporting) return;

    if(gesture) cancelGesture();
    if(drafts.dirtyCount||drafts.busy) {toast('Save your changes first, then export');return;}
    if($('export-result').open) $('export-result').close();
    resetExportResult();
    exporting=true;updateSaveStatus();$('export').textContent='Exporting…';
    try {
      const response=await downloadDeck($('texture-mode').value);
      if(!response.ok) {
        const problem=await response.json().catch(()=>({error:'Export service unavailable, please retry.'}));
        showExportFailure(problem);return;
      }
      downloadBlob(await response.blob(),'image-layers.pptx');
      $('export-result-title').textContent='PPTX exported';
      $('export-message').textContent='File downloaded, using saved edits of all images.';
      $('export-capabilities').textContent='Text boxes allow wording changes and shapes allow style changes; images only move, resize and change opacity, and text inside images cannot be edited directly.';
      try {
        const report=await exportReport(response.headers.get('X-Pptx-Export-Id')||''),count=report.summary;
        $('export-summary').textContent=t('{slides} pages · {textboxes} text boxes · {shapes} shapes · {images} images',{slides:count.slides,textboxes:count.textboxes,shapes:count.shapes,images:count.images})+(count.hiddenLayers?t('; {n} hidden layers not exported',{n:count.hiddenLayers}):'');
        const fontStatus=report.fontEmbedding?.status;
        const missingFonts=[...new Set((report.fontEmbedding?.fonts||[]).filter(font=>font.status==='not_embedded').map(font=>font.family))];
        $('export-fonts').textContent=fontStatus==='embedded'?t('Fonts are embedded in the PPTX.')+t({full:'Full font files kept.',common:"Common Chinese, symbols and this deck's characters kept.",used:"This deck's characters and basic glyphs kept."}[report.fontEmbedding?.strategy]??'')+t('Confirm the editing result in your local presentation software.')
          :fontStatus==='not_required'||!report.fonts.length?t('This export has no text fonts to embed.')
          :t(fontStatus==='partial'?'Some fonts could not be embedded in the PPTX.':'Fonts were not embedded in the PPTX.')+t('Check the report and install them on the editing machine: {fonts}.',{fonts:(missingFonts.length?missingFonts:report.fonts).join(', ')});
        $('export-notes').replaceChildren(...report.feedback.map(note=>{const li=document.createElement('li');li.textContent=note;return li;}));
        lastExportReport=report;$('download-export-report').hidden=false;
      } catch {
        $('export-summary').textContent='Export notes could not be loaded; the file was downloaded. Check fonts, text edges and shapes in PowerPoint.';
      }
      $('export-result').showModal();
    } catch {showExportFailure({error:'Export did not finish; check that the editing service is still running and retry.'});}
    finally {exporting=false;$('export').textContent='Export PPTX';updateSaveStatus();}
  }
  $('download-textures').hidden=!remote.hasTextures;
  $('download-textures').onclick=async()=>{
    const button=$('download-textures');button.disabled=true;button.textContent='Packaging…';
    try {
      const response=await fetch('api/export/textures');
      if(!response.ok)throw new Error((await response.json()).error||'Texture download failed');
      downloadBlob(await response.blob(),'image-layer-textures.zip');
      toast('Textures downloaded; unzip and pick the PNGs in PowerPoint');
    } catch(error){toast(error.message);}
    finally {button.disabled=false;button.textContent='Download textures';}
  };
  $('export').onclick=exportDocument;
  $('retry-export').onclick=exportDocument;
  $('download-export-report').onclick=()=>{if(lastExportReport)downloadBlob(new Blob([JSON.stringify(lastExportReport,null,2)+'\n'],{type:'application/json'}),'image-layers-export-report.json');};
  $('locate-export-layer').onclick=async()=>{
    const context=exportFailureContext;if(!context)return;
    $('export-result').close();originalMode=false;
    await chooseSample(sampleKey({dataset:context.dataset,id:context.sample_id}));select(context.layer_id);fitCanvas();
    [...$('layer-list').children].find(node=>node.dataset.id===context.layer_id)?.scrollIntoView({block:'nearest'});
    toast(t('Located "{label}"; adjust, then Save and export again',{label:context.layer_label}));
  };
  document.addEventListener('keydown',event => {
    if((event.ctrlKey||event.metaKey)&&event.key.toLowerCase()==='s') {event.preventDefault();saveDocument();return;}
    if(event.target.closest('input,select,textarea,[contenteditable=true]'))return;
    if((event.ctrlKey||event.metaKey)&&event.key.toLowerCase()==='z') {event.preventDefault();event.shiftKey?redo():undo();return;}
    if(event.code==='Space' && !event.target.closest('button,a,.layer-row')) {event.preventDefault();spaceHeld=true;$('viewport').classList.add('space-pan');}
    if(event.key.toLowerCase()==='v')setTool('select');if(event.key.toLowerCase()==='h')setTool('hand');
    if(event.key==='Escape'){cancelGesture();select(null);}
    if(event.key==='Home'){event.preventDefault();fitCanvas();}
    if(originalMode&&['ArrowLeft','ArrowRight','ArrowUp','ArrowDown'].includes(event.key)) {
      event.preventDefault();camera.x+=event.key==='ArrowLeft'?20:event.key==='ArrowRight'?-20:0;camera.y+=event.key==='ArrowUp'?20:event.key==='ArrowDown'?-20:0;updateCamera();return;
    }
    const item=selected();
    if(item&&!item.locked&&['ArrowLeft','ArrowRight','ArrowUp','ArrowDown'].includes(event.key)) {
      event.preventDefault();const step=event.shiftKey?10:1;perform(()=>{item.x=clamp(item.x+(event.key==='ArrowLeft'?-step:event.key==='ArrowRight'?step:0),-1000000,1000000);item.y=clamp(item.y+(event.key==='ArrowUp'?-step:event.key==='ArrowDown'?step:0),-1000000,1000000);});
    }
  });
  document.addEventListener('keyup',event=>{if(event.code==='Space'){spaceHeld=false;$('viewport').classList.remove('space-pan');}});
  window.addEventListener('blur',()=>{spaceHeld=false;$('viewport').classList.remove('space-pan');cancelGesture();});
  new ResizeObserver(()=>{if(current&&!gesture)fitCanvas();}).observe($('viewport'));
  window.addEventListener('beforeunload',event=>{if(drafts.dirtyCount||drafts.busy){event.preventDefault();event.returnValue='';}});
  $('wipe-position').oninput=()=>$('wipe').style.setProperty('--wipe',$('wipe-position').value+'%');
  $('wipe-position').addEventListener('pointerdown',e=>e.stopPropagation());
  $('viewport').addEventListener('dblclick',event=>{
    const host=event.target.closest('.canvas-layer');
    if(!host||originalMode||tool!=='select')return;
    const item=state.items.find(layer=>layer.id===host.dataset.layerId);
    if(item?.text&&cropMap.get(item.id).svg)editOnCanvas(host,item,event,(slot,value,verticalIndex)=>perform(()=>{if(verticalIndex!==undefined){item.blocks??={};item.blocks[verticalIndex]??={};item.blocks[verticalIndex].text=value;}else item.text[slot]=value;const index=cropMap.get(item.id).textBlocks.findIndex(b=>b.slots.includes(slot));if(index>=0)blockSelections.set(blockKey(item),index);}),cropMap.get(item.id).textBlocks);
  });
  $('save').onclick=saveDocument;
  $('close-export-result').onclick=()=>$('export-result').close();
  updateSaveStatus();
  $('sample').innerHTML=rows.map(row=>`<option value="${esc(sampleKey(row))}">${esc(row.id+' · '+row.title)}${row.status==='error'?' · partially or entirely unfinished':''}</option>`).join('');
  if(!rows.length) {$('empty-state').hidden=false;$('empty-message').textContent='No editable images';$('export').disabled=true;return;}
  await chooseSample(new URLSearchParams(location.search).get('sample')||sampleKey(rows[0]));
}
start().catch(error=>{
  document.getElementById('load-message').firstChild.textContent='Cannot open the page · '+error.message+' ';
  const retry=document.getElementById('retry-load');retry.hidden=false;retry.onclick=()=>location.reload();
});
