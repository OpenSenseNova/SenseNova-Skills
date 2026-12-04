"""结构操作保留内容身份与原有像素；分组不栅格化子对象。"""
try:
    from .png_artifact import write_artifact
except ImportError:
    from png_artifact import write_artifact
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

try:
    from .editor_source import canonical, digest, local_asset, source_document, save_revision, effective_scene
    from .editor_document import initial_state
except ImportError:
    from editor_source import canonical, digest, local_asset, source_document, save_revision, effective_scene
    from editor_document import initial_state


def stage_structure(run, original, scene, state, operation):
    scene=copy.deepcopy(scene);updated=copy.deepcopy(state)
    layers={l['boxId']:l for l in scene['layers']};items={i['id']:i for i in updated['items']}
    kind=operation.get('action');ids=operation.get('layers',[])
    if kind=='undo_source':
        if not state.get('sceneRevision'):
            raise ValueError('没有可回退的源码或结构修订')
        record=json.loads(local_asset(run,'editor-sources/scenes/'+state['sceneRevision']+'.json').read_bytes())
        if record.get('before_state') is None:
            raise ValueError('该修订没有可回退快照')
        updated=record['before_state'];scene=effective_scene(run,original,updated)
        return dict(state=updated,scene=scene)
    if not isinstance(ids,list) or not ids or len(set(ids))!=len(ids) or any(lid not in layers for lid in ids):
        raise ValueError('请选择有效且不重复的图层')
    if any(items[lid]['locked'] for lid in ids):
        raise ValueError('请先解锁所选图层')
    assets={}
    if state.get('sceneRevision'):
        record=json.loads(local_asset(run,'editor-sources/scenes/'+state['sceneRevision']+'.json').read_bytes())
        assets.update(record['assets'])
    groups=scene.setdefault('groups',[])
    if kind=='group':
        if len(ids)<2:
            raise ValueError('组合至少需要两个图层')
        if any(set(ids)&set(g['layers']) for g in groups):
            raise ValueError('请先取消已有组合，再重新分配归属')
        order=sorted(items,key=lambda lid:(items[lid]['z'],lid));positions=sorted(order.index(lid) for lid in ids)
        if positions!=list(range(positions[0],positions[-1]+1)):
            raise ValueError('组合成员之间还有其他图层；请先调整层序，避免改变遮挡关系')
        groups.append(dict(id='group-'+uuid4().hex[:12],label=operation.get('label') or '组合',layers=[order[i] for i in positions]))
    elif kind=='ungroup':
        scene['groups']=[g for g in groups if not set(ids)&set(g['layers'])]
    elif kind=='delete':
        if len(ids)==len(layers):
            raise ValueError('页面至少保留一个图层')
        scene['layers']=[l for l in scene['layers'] if l['boxId'] not in ids]
        updated['items']=[i for i in updated['items'] if i['id'] not in ids]
        for group in groups:
            group['layers']=[lid for lid in group['layers'] if lid not in ids]
        scene['groups']=[g for g in groups if len(g['layers'])>1]
    elif kind=='duplicate':
        for lid in ids:
            child=copy.deepcopy(layers[lid]);child_id=lid+'-copy-'+uuid4().hex[:8]
            child.update(boxId=child_id,label=(child.get('label') or lid)+' 副本',ancestry=dict(layer=lid,operation='duplicate'))
            child_item={**copy.deepcopy(items[lid]),'id':child_id,'z':items[lid]['z']+.5}
            scene['layers'].append(child);updated['items'].append(child_item)
    elif kind=='split':
        if len(ids)!=1:
            raise ValueError('每次拆分一个内容图层')
        lid=ids[0];layer=layers[lid];item=items[lid]
        content=layer.get('textContent')
        if not content or len(content['lines'])<2:
            raise ValueError('该层没有多个独立内容单元；可先在源码编辑中拆成多条 lines')
        initial=next(i for i in initial_state(run,scene)['items'] if i['id']==lid)
        if item.get('opacity',1)!=1:
            raise ValueError('请先将整层不透明度恢复为 100%，避免拆分改变重叠区域透明度')
        if item.get('text')!=initial.get('text') or any(item.get(k) for k in ('style','effects','blocks','parts')):
            raise ValueError('请先通过重建源码保存文字与样式，再拆分内容，以保留当前视觉结果')
        units=[]
        for index,line in enumerate(content['lines']):
            if line.get('native_group'):
                continue
            units.append([index,*[i for i,r in enumerate(content['lines']) if r.get('native_group')==line['content_id']]])
        if len(units)<2:
            raise ValueError('此层是一个完整排版单元，不能拆开内部联动列')
        children=[];child_items=[]
        for n,indices in enumerate(units):
            prefix='editor-sources/assets/'+uuid4().hex;folder=local_asset(run,prefix);folder.mkdir(parents=True)
            for name in layer.get('textureFiles',[])+layer.get('materialFiles',[]):
                origin=local_asset(run,name);target=folder/origin.parent.name/origin.name;target.parent.mkdir(parents=True,exist_ok=True);write_artifact(target, origin.read_bytes())
            request=dict(kind='content_slice',document={},crop=layer['crop'],dir=str(folder),sourceSvg=str(local_asset(run,layer['svg'])),content=content,indices=indices)
            result=subprocess.run([os.environ.get('NODE','node'),str(Path(__file__).with_name('source-revision-cli.mjs'))],input=json.dumps(request),capture_output=True,text=True,timeout=120,env={**os.environ,'TEXT_PYTHON':sys.executable})
            value=json.loads(result.stdout)
            if result.returncode or not value.get('ok'):
                raise ValueError(value.get('error','内容拆分失败'))
            child=copy.deepcopy(layer);child_id=lid+'-part-'+str(n+1)+'-'+uuid4().hex[:6]
            child.update(boxId=child_id,label=(layer.get('label') or lid)+' · '+str(n+1),svg=prefix+'/layer.svg',image=prefix+'/output.png',textContent=value['report'],sourceRevision=digest(canonical(indices)),ancestry=dict(layer=lid,content_ids=[content['lines'][i]['content_id'] for i in indices],operation='split'))
            child.pop('sourceEdit',None);child.pop('textLayout',None);child.pop('formulaLayout',None)
            render=copy.deepcopy((layer.get('quality') or {}).get('fontRender') or {})
            render.pop('sourceText',None);render.pop('inputCrop',None)
            for resource in render.get('resources',[]):
                resource['file']=os.path.relpath(local_asset(run,layer['svg']).parent/resource['file'],folder)
            child['quality']={'fontRender':render}
            for field,category in [('textureFiles','textures/'),('materialFiles','materials/')]:
                child[field]=[prefix+'/'+f['file'] for f in value['files'] if f['file'].startswith(category)]
            child['materialFiles'] += [prefix+'/'+f['file'] for f in value['files'] if f['file'].startswith('texture_masks/')]
            child['sourceEdit']=source_document(run,child)
            child_item=next(i for i in initial_state(run,{**scene,'layers':[child]})['items'])
            child_item.update({k:item[k] for k in ('x','y','width','height','visible','locked','opacity')});child_item['z']=item['z']+n/(len(units)+1)
            children.append(child);child_items.append(child_item)
            assets.update({prefix+'/'+f['file']:f['sha256'] for f in value['files']})
        scene['layers']=[l for l in scene['layers'] if l['boxId']!=lid]+children
        updated['items']=[i for i in updated['items'] if i['id']!=lid]+child_items
        for group in groups:
            group['layers']=[new for member in group['layers'] for new in ([c['boxId'] for c in children] if member==lid else [member])]
    else:
        raise ValueError('未知结构操作')
    order=sorted(updated['items'],key=lambda i:(i['z'],i['id']))
    for z,item in enumerate(order):item['z']=z
    by_id={i['id']:i for i in updated['items']}
    for layer in scene['layers']:layer['z_index']=by_id[layer['boxId']]['z']
    revision=save_revision(run,original,scene,assets,state.get('sceneRevision'),state);updated['sceneRevision']=revision
    return dict(state=updated,scene=scene)
