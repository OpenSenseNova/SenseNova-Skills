import {t,L} from './i18n.mjs';
  const gradientFields=[
    ['start','Start color','color','#1268CC'],['end','End color','color','#52D5D8'],
    ['angle','Linear gradient angle °','number',0,0,360],['cx','Center X %','number',50,0,100],
    ['cy','Center Y %','number',50,0,100],['radius','Radius (short side %)','number',50,1,10000]
  ];
  function gradientValue(mode,v){
    const colors=[v.start,v.end];
    return mode==='radial'?{type:'radial',colors,center:[v.cx/100,v.cy/100],radius:v.radius/100}:{angle:v.angle,colors};
  }
  function gradientFieldsFor(value={}){
    return {angle:value.angle,start:value.colors?.[0],end:value.colors?.[1],
      cx:(value.center?.[0]??.5)*100,cy:(value.center?.[1]??.5)*100,radius:(value.radius??.5)*100};
  }
  const definitions = [
    {key:'fill_opacity', title:'Fill opacity', defaults:1, fields:[['opacity','Opacity %','number',100,0,100]]},
    {key:'stroke', title:'Stroke', defaults:{color:'#000000',width_px:2,opacity:1,paint_order:'stroke_below'}, fields:[
      ['color','Stroke color','color','#000000'],['width_px','Stroke width px','number',2,.01,1000],
      ['opacity','Stroke opacity %','number',100,0,100],['paint_order','Stroke order','select',[['stroke_below','Below fill'],['stroke_above','Above fill']]],...gradientFields]},
    {key:'text_shadow', title:'Shadow / outer glow', defaults:[{color:'#000000',offset_x_px:2,offset_y_px:2,blur_px:4,opacity:.5}], fields:[
      ['color','Effect color','color','#000000'],['opacity','Effect opacity %','number',50,0,100],
      ['offset_x_px','Horizontal offset px','number',2,-1000,1000],['offset_y_px','Vertical offset px','number',2,-1000,1000],
      ['blur_px','Blur radius px','number',4,0,1000],['backColor','Second layer color','color','#1268CC'],
      ['backBlur','Second layer blur px','number',9,0,512],['backOpacity','Second layer opacity %','number',70,0,100],
      ['backX','Second layer horizontal offset px','number',0,-1000,1000],['backY','Second layer vertical offset px','number',0,-1000,1000]]},
    {key:'fill_gradient', title:'Glyph gradient', defaults:{angle:0,colors:['#1268CC','#52D5D8']}, fields:gradientFields},
    {key:'text_decoration', title:'Decoration lines', defaults:[], fields:[
      ['underline','Underline','checkbox',false],['line-through','Line-through','checkbox',false],['overline','Overline','checkbox',false]]}
  ];
  export class TextEffectControls {
    constructor(container, apply) {
      this.container=container; this.apply=apply; this.groups=new Map();
      this.sourceNote=document.createElement('p');this.sourceNote.className='small-note';container.append(this.sourceNote);
      for(const def of definitions) {
        const details=document.createElement('details'); details.className='effect-control';
        const summary=document.createElement('summary');summary.textContent=def.title;details.append(summary);
        const modeLabel=document.createElement('label');modeLabel.className='edit-field';modeLabel.textContent=def.title+' mode';
        const mode=document.createElement('select');mode.id='effect-'+def.key+'-mode';mode.setAttribute('aria-label',def.title+' mode');
        const choices=[['inherit','Keep as is'],...(def.key==='fill_opacity'?[]:[['none','Disable effect']]),['custom',def.key==='fill_gradient'?'Linear gradient':'Custom'],
          ...(def.key==='stroke'?[['linear','Linear gradient']]:[]),...(['fill_gradient','stroke'].includes(def.key)?[['radial','Radial gradient']]:[]),
          ...(def.key==='text_shadow'?[['glow','Outer glow (zero offset)'],['dual','Two-layer light']]:[])];
        for(const [value,label] of choices){const option=new Option(label,value);mode.add(option);}
        modeLabel.append(mode);details.append(modeLabel);
        const fields=document.createElement('div');fields.className='style-fields';details.append(fields);
        const inputs={};
        for(const [name,label,type,value,min,max] of def.fields) {
          const field=document.createElement('label');field.textContent=label;
          const input=document.createElement(type==='select'?'select':'input');
          if(type==='select'){for(const [v,l] of value)input.add(new Option(l,v));}
          else {input.type=type;if(type==='number'){input.min=min;input.max=max;input.step='any';input.required=true;}}
          input.id='effect-'+def.key+'-'+name;input.setAttribute('aria-label',label);field.append(input);fields.append(field);inputs[name]=input;
          if(type==='color'){
            const hex=document.createElement('output');hex.htmlFor=input.id;
            field.append(hex);input.oninput=()=>{hex.textContent=input.value.toUpperCase();};
          }
        }
        const button=document.createElement('button');button.textContent='Apply '+def.title;button.className='effect-apply';details.append(button);
        if(def.key==='text_decoration'){
          const note=document.createElement('p');note.className='small-note';note.textContent='Overline is a separate line in PPTX; adjust its length after editing text.';details.append(note);
        }
        button.onclick=()=> {
          if(this.disabled)return;
          if(Object.values(inputs).some(i=>!i.disabled&&!i.reportValidity()))return;
          let value;
          if(mode.value==='none')value=['text_shadow','text_decoration'].includes(def.key)?[]:null;
          else if(mode.value!=='inherit'){
            const v=Object.fromEntries(def.fields.map(([name,,type])=>[name,type==='checkbox'?inputs[name].checked:type==='number'?Number(inputs[name].value):inputs[name].value]));
            if(def.key==='fill_opacity')value=v.opacity/100;
            if(def.key==='stroke'){
              value={color:v.color,width_px:v.width_px,opacity:v.opacity/100,paint_order:v.paint_order};
              if(['linear','radial'].includes(mode.value))value.gradient=gradientValue(mode.value,v);
            }
            if(def.key==='text_shadow'){
              const offset=mode.value==='custom';
              value=[{color:v.color,opacity:v.opacity/100,blur_px:v.blur_px,offset_x_px:offset?v.offset_x_px:0,offset_y_px:offset?v.offset_y_px:0}];
              if(mode.value==='dual')value.push({color:v.backColor,opacity:v.backOpacity/100,blur_px:v.backBlur,offset_x_px:v.backX,offset_y_px:v.backY});
            }
            if(def.key==='fill_gradient')value=gradientValue(mode.value,v);
            if(def.key==='text_decoration')value=Object.keys(v).filter(k=>v[k]);
          }
          this.apply(def.key,value);
        };
        const group={def,mode,fields,inputs,button};this.groups.set(def.key,group);
        mode.onchange=()=>this.toggle(group);
        container.append(details);
      }
    }
    toggle(group) {
      const editing=!['inherit','none'].includes(group.mode.value);
      const mode=group.mode.value==='inherit'?group.sourceMode:group.mode.value;
      group.fields.hidden=!editing&&!(group.mode.value==='inherit'&&group.hasSource);
      for(const [name,input] of Object.entries(group.inputs)){
        let show=true;
        if(['cx','cy','radius'].includes(name))show=mode==='radial';
        if(name==='angle')show=mode==='linear'||(group.def.key==='fill_gradient'&&mode==='custom');
        if(['start','end'].includes(name)&&group.def.key==='stroke')show=['linear','radial'].includes(mode);
        if(name.startsWith('back'))show=mode==='dual';
        input.parentElement.hidden=!show;
        input.disabled=this.disabled||!editing||!show||(['glow','dual'].includes(mode)&&name.startsWith('offset_'));
        if(name==='blur_px')input.max=mode==='dual'?512:1000;
      }
    }
    render(item,info={},disabled=false) {
      this.disabled=disabled;
      this.sourceNote.hidden=!info.unavailable;
      this.sourceNote.textContent=info.unavailable?'Source effect parameters cannot be fully read; keeping them as is is safe, customizing overrides them uniformly.':'';
      for(const group of this.groups.values()) {
        const {def,mode,inputs,button}=group,own=Object.hasOwn(item.effects||{},def.key),override=item.effects?.[def.key];
        mode.value=!own?'inherit':override===null||(Array.isArray(override)&&!override.length)?'none':'custom';
        const original=info.mixed?.includes(def.key)?undefined:info.values?.[def.key];
        function effectMode(v){
          if(def.key==='stroke'&&v?.gradient)return v.gradient.type==='radial'?'radial':'linear';
          if(def.key==='fill_gradient'&&v?.type==='radial')return 'radial';
          if(def.key==='text_shadow'&&v?.length){
            if(v.length===2)return 'dual';
            if(!v[0].offset_x_px&&!v[0].offset_y_px)return 'glow';
          }
          return 'custom';
        }
        group.sourceMode=effectMode(original);
        if(mode.value==='custom')mode.value=effectMode(override);
        group.hasSource=original!=null&&(!Array.isArray(original)||original.length>0);
        const inherited=mode.options[0];
        if(info.mixed?.includes(def.key))inherited.textContent='Mixed value';
        else if(info.unavailable)inherited.textContent='Cannot read source effect';
        else if(original==null||(Array.isArray(original)&&!original.length))inherited.textContent='Off';
        else if(def.key==='fill_opacity')inherited.textContent=Math.round(original*100)+'%';
        else if(def.key==='stroke')inherited.textContent=t('Source stroke {w} px · {paint}',{w:original.width_px,paint:original.gradient?.colors.join(' → ')??original.color});
        else if(def.key==='text_shadow')inherited.textContent=original.map(v=>v.color+' / '+v.blur_px+' px').join(' + ');
        else if(def.key==='fill_gradient')inherited.textContent=t('{type} {stops}',{type:L('Radial ','径向 '),stops:original.colors.join(L(', ','、'))});
        else inherited.textContent=t('Source decoration {list}',{list:original.join(L(', ','、'))});
        const raw=(own?override:original)??def.defaults;
        let value=raw;
        if(def.key==='fill_opacity')value={opacity:raw*100};
        if(def.key==='text_shadow')value={...(raw[0]||def.defaults[0]),backColor:raw[1]?.color,backBlur:raw[1]?.blur_px,
          backOpacity:(raw[1]?.opacity??.7)*100,backX:raw[1]?.offset_x_px,backY:raw[1]?.offset_y_px};
        if(def.key==='stroke')value={...raw,...gradientFieldsFor(raw.gradient)};
        if(def.key==='fill_gradient')value=gradientFieldsFor(raw);
        for(const [name,,type,fallback] of def.fields){
          const input=inputs[name];let v=def.key==='text_decoration'?raw.includes(name):value[name];
          if(name==='opacity'&&def.key!=='fill_opacity')v=(v??1)*100;
          if(type==='checkbox')input.checked=!!v;
          else input.value=type==='color'&&!/^#[\da-f]{6}$/i.test(v||'')?fallback:v??(type==='select'?fallback[0][0]:fallback);
          if(type==='color')input.oninput();
        }
        mode.disabled=button.disabled=disabled;this.toggle(group);
      }
    }
  }

export function showProperties($,text,properties,keepEditing=false){
  const controls=text?{fontFamily:'font-family',fontSize:'font-size',fontWeight:'font-weight',fill:'text-fill'}:
    {fill:'shape-fill',stroke:'shape-stroke',strokeWidth:'stroke-width'};
  for(const [field,id] of Object.entries(controls)){
    const input=$(id),entry=properties[field];
    if(!entry||(keepEditing&&document.activeElement===input&&input.dataset.typing==='true'))continue;
    let value=entry.status==='value'?String(entry.value):'';
    if(field==='fontFamily')value=value.replace(/ (embedded font)$/,'');
    if(input.type==='number')value=value.replace(/px$/,'');
    const values=(entry.values||[]).map(v=>String(v).replace(/ (embedded font)$/,''));
    const hint=entry.status==='mixed'?'Mixed · '+values.join(' / '):entry.status==='unknown'?'Unknown':'';
    if(input.tagName==='SELECT'){
      input.querySelector('[data-source]')?.remove();
      if(value&&![...input.options].some(option=>option.value===value)){
        const option=new Option(value,value);option.dataset.source='';input.add(option);
      }
      input.options[0].textContent=hint||'Clear override';
    }else input.placeholder=hint;
    input.value=value;
    input.dataset.currentValue=value;
    const picker=$(id+'-picker');
    if(picker)syncSwatch(picker,value,values);
  }
}

const colorContext=document.createElement('canvas').getContext('2d');
function solidColor(value){
  if(!value||!CSS.supports('color',value)||/currentcolor|var\(/i.test(value))return null;
  colorContext.fillStyle='#000000';
  colorContext.fillStyle=value;
  return colorContext.fillStyle;
}

export function syncSwatch(picker,value,mixed=[]){
  const color=solidColor(value);
  const colors=(color?[color]:mixed.map(solidColor).filter(Boolean));
  const chip=picker.parentElement;
  if(colors.length>1){
    const stops=colors.map((v,i)=>v+' '+(i*100/colors.length)+'% '+((i+1)*100/colors.length)+'%');
    chip.style.background='linear-gradient(90deg,'+stops.join(',')+')';
  }else chip.style.background=colors[0]||'';
  picker.value=color&&/^#[\da-f]{6}$/i.test(color)?color:'#000000';
  picker.title=value||mixed.join(' / ')||'Choose color';
}
