"""不可变源码场景修订；预览、保存重开和离线 PPTX 共用同一资产绑定。"""
try:
    from .png_artifact import write_artifact
except ImportError:
    from png_artifact import write_artifact
import copy
import base64
import io
from PIL import Image
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from uuid import uuid4


def digest(value):
    return hashlib.sha256(value).hexdigest()


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()


def local_asset(run, name):
    file = (Path(run)/name).resolve()
    if not file.is_relative_to(Path(run).resolve()):
        raise ValueError('修订资源超出运行目录')
    return file


def load_revision(run, scene, revision):
    if not isinstance(revision, str) or not re.fullmatch(r'[0-9a-f]{64}', revision):
        raise ValueError('无效源码修订标识')
    data = local_asset(run, 'editor-sources/scenes/'+revision+'.json').read_bytes()
    if digest(data) != revision:
        raise ValueError('源码修订清单校验失败')
    record = json.loads(data)
    if record.get('version') != 1 or record['base_sha256'] != digest(canonical(scene)):
        raise ValueError('源码修订对应的原始场景已变化')
    for name, sha in record['assets'].items():
        if digest(local_asset(run, name).read_bytes()) != sha:
            raise ValueError('源码修订素材校验失败：'+name)
    revised = record['scene']
    if (revised['dataset'], revised['sample_id']) != (scene['dataset'], scene['sample_id']):
        raise ValueError('源码修订页面不匹配')
    return copy.deepcopy(revised)


def effective_scene(run, scene, state):
    return load_revision(run, scene, state['sceneRevision']) if state and state.get('sceneRevision') else copy.deepcopy(scene)


def save_revision(run, original, scene, assets, parent=None, before_state=None):
    record = dict(version=1, base_sha256=digest(canonical(original)), scene=scene, assets=assets, parent=parent, before_state=before_state)
    data = canonical(record); sha = digest(data)
    file = local_asset(run, 'editor-sources/scenes/'+sha+'.json')
    file.parent.mkdir(parents=True, exist_ok=True)
    if not file.exists():
        pending = file.with_suffix('.'+uuid4().hex+'.pending')
        pending.write_bytes(data); pending.replace(file)
    return sha


def source_document(run, layer):
    if layer.get('sourceEdit'):
        return copy.deepcopy(layer['sourceEdit'])
    report = (layer.get('quality') or {}).get('fontRender') or {}
    if layer.get('svg'):
        folder = local_asset(run, layer['svg']).parent
        file = folder/'font-render.json'
        if file.is_file():
            report = json.loads(file.read_text())
    text = report.get('sourceText')
    crop = report.get('inputCrop') or layer['crop']
    if text:
        return dict(kind='text', document=copy.deepcopy(text), inputCrop=crop)
    if layer.get('textContent'):
        allowed = {'content_id','selection_styles','content_type','math_style','text','font_family','font_size_px','font_weight','font_style','color','bbox','ink_bbox','baseline_y','paragraph_id','align','rotation_deg','skew_x_deg','skew_convention','writing_mode','text_orientation','letter_spacing_px','visual_font_candidates','style_runs','fill_gradient','fill_pattern','fill_opacity','stroke','text_shadow','opacity','word_spacing_px','text_transform','text_decoration','text_decoration_color','text_decoration_thickness_px','text_decoration_offset_px','baseline_path','line_height_px','line_layouts'}
        rows = []
        for row in layer['textContent']['lines']:
            for line in row.get('source_lines') or [row]:
                if line.get('native_group'):
                    continue
                saved = {k:v for k,v in line.items() if k in allowed}
                if 'style_runs' in saved:
                    saved['style_runs'] = [{k:v for k,v in run.items() if k in allowed | {'start','end','baseline_shift_px','vertical_align'} and k not in {'content_id','selection_styles'}} for run in saved['style_runs']]
                rows.append(saved)
        origin = layer['textContent']['output_origin']
        crop = {**crop, 'x':crop['x']-origin[0], 'y':crop['y']-origin[1]}
        return dict(kind='text', document=dict(lines=rows), inputCrop=crop)
    if layer.get('editableKind') in ('text','formula') and layer.get('svg'):
        prediction = local_asset(run, layer['svg']).parent/'prediction.json'
        if prediction.is_file() and (text := json.loads(prediction.read_text()).get('text')):
            return dict(kind='text', document=text, inputCrop=crop)
    if layer.get('editableKind') == 'geometry' and layer.get('svg'):
        return dict(kind='vector', document=local_asset(run, layer['svg']).read_text(), inputCrop=crop)
    if layer.get('directExtraction') or layer.get('pipeline') == 'direct_extraction':
        spec = (layer.get('directExtraction') or {}).get('parameters') or dict(operation='contour_clip', contour=dict(type='rect', bbox=[crop['x'],crop['y'],crop['x']+crop['width'],crop['y']+crop['height']]))
        return dict(kind='extraction', document=spec, inputCrop=crop)
    return None


def stage_source(run, original, scene, state, lid, proposal):
    try:
        from .editor_document import initial_state, layer_fonts
    except ImportError:
        from editor_document import initial_state, layer_fonts
    layers = {layer['boxId']:layer for layer in scene['layers']}
    if lid not in layers:
        raise ValueError('未知源码图层')
    old = layers[lid]
    previous = source_document(run, old)
    if previous is None or proposal.get('kind') != previous['kind']:
        raise ValueError('此图层不支持该源码类型')
    item = next(i for i in state['items'] if i['id'] == lid)
    if item.get('locked'):
        raise ValueError('请先解锁图层')
    prefix = 'editor-sources/assets/'+uuid4().hex
    folder = local_asset(run, prefix); folder.mkdir(parents=True)
    for name in old.get('textureFiles', [])+old.get('materialFiles', []):
        source_file=local_asset(run,name)
        target=folder/source_file.parent.name/source_file.name
        target.parent.mkdir(parents=True,exist_ok=True);write_artifact(target, source_file.read_bytes())
    font_cache = local_asset(run, '.cache/runtime/editor-fonts')
    (font_cache/'common').mkdir(parents=True, exist_ok=True)
    for layer in scene['layers']:
        if not layer.get('svg'):
            continue
        for alias, (family, data) in layer_fonts(run, layer, scene=scene).items():
            file = font_cache/'common'/(digest(data)+'.ttf')
            if not file.exists():
                file.write_bytes(data)
    request = dict(kind=previous['kind'], document=proposal['document'], previous=previous['document'], dir=str(folder),
                   crop=previous['inputCrop'], sourcePath=str(local_asset(run, scene['source'])), fontsDir=str(font_cache), canvas=scene['canvas'])
    source_hash = digest(local_asset(run, scene['source']).read_bytes())
    if proposal.get('source_sha256') and proposal['source_sha256'] != source_hash:
        raise ValueError('取样原图已变化，请重新打开源码编辑')
    manual = copy.deepcopy(previous.get('manualMaterials', []))
    for entry in proposal.get('donorMasks', []):
        box = entry.get('source_box')
        if not isinstance(box,list) or len(box)!=4 or any(type(n) is not int for n in box) or min(box[:2])<0 or min(box[2:])<16 or max(box[2:])>2048 or box[2]*box[3]>524288:
            raise ValueError('无效的材质取样框')
        raw = base64.b64decode(entry['png'],validate=True)
        with Image.open(io.BytesIO(raw)) as mask:
            if mask.format!='PNG' or mask.size!=tuple(box[2:]) or mask.is_animated:
                raise ValueError('材质 donor mask 尺寸不匹配')
            stream=io.BytesIO();mask.convert('L').point(lambda value:255 if value>=128 else 0).save(stream,format='PNG');raw=stream.getvalue()
        sha=digest(raw);name=prefix+'/texture_masks/'+sha+'.png'
        file=local_asset(run,name);file.parent.mkdir(parents=True,exist_ok=True);write_artifact(file, raw)
        manual=[r for r in manual if r['source_box']!=box]+[dict(source_box=box,mask=name,mask_sha256=sha,source_sha256=source_hash)]
    request['materialOverrides']=[{**r,'maskFile':str(local_asset(run,r['mask']))} for r in manual]
    if proposal.get('alphaMask'):
        entry=proposal['alphaMask'];raw=base64.b64decode(entry['png'],validate=True)
        with Image.open(io.BytesIO(raw)) as mask:
            if mask.format!='PNG' or mask.is_animated or mask.width*mask.height>32000000:
                raise ValueError('无效提取 alpha mask')
            stream=io.BytesIO();mask.convert('L').save(stream,format='PNG');raw=stream.getvalue()
        sha=digest(raw);file=folder/'alpha_masks'/(sha+'.png');file.parent.mkdir(parents=True,exist_ok=True);write_artifact(file, raw)
        request['document']=dict(operation='alpha_mask',output_bbox=entry['output_bbox'],alpha_mask=dict(sha256=sha,source_sha256=source_hash))
    elif previous['kind']=='extraction' and request['document'].get('operation')=='alpha_mask':
        sha=request['document']['alpha_mask']['sha256']
        prior=local_asset(run,old['image']).parent/'alpha_masks'/(sha+'.png')
        destination=folder/'alpha_masks'/(sha+'.png');destination.parent.mkdir(parents=True,exist_ok=True);write_artifact(destination, prior.read_bytes())
    completed = subprocess.run([os.environ.get('NODE', 'node'), str(Path(__file__).with_name('source-revision-cli.mjs'))],
        input=json.dumps(request), capture_output=True, text=True, timeout=300,
        env={**os.environ, 'TEXT_PYTHON':sys.executable})
    try:
        result = json.loads(completed.stdout)
    except ValueError:
        raise ValueError('源码预览失败：'+completed.stderr[-2000:])
    if completed.returncode or not result.get('ok'):
        raise ValueError(result.get('error', '源码预览失败'))
    layer = copy.deepcopy(old)
    for key in ('textLayout','textContent','formulaLayout','quality','textureFiles','materialFiles','editor','directExtraction'):
        layer.pop(key, None)
    layer.update(image=prefix+'/'+result['image'], svg=prefix+'/'+result['svg'] if result['svg'] else None,
                 crop=result['frame'], editableKind=result['editableKind'], producer=result['producer'],
                 sourceEdit=dict(kind=previous['kind'], document=result.get('document',request['document']), inputCrop=previous['inputCrop'], source_sha256=source_hash, manualMaterials=manual),
                 sourceRevision=digest(canonical(proposal)))
    if previous['kind'] == 'text':
        layer.update(textContent=result['report']['unifiedText'], quality=dict(fontRender=result['report']))
    elif previous['kind'] == 'extraction':
        layer['directExtraction'] = result['report']
    for field, category in [('textureFiles','textures/'),('materialFiles','materials/')]:
        layer[field] = [prefix+'/'+f['file'] for f in result['files'] if f['file'].startswith(category)]
    layer['materialFiles'] += [prefix+'/'+f['file'] for f in result['files'] if f['file'].startswith('texture_masks/')]
    scene = copy.deepcopy(scene)
    scene['layers'] = [layer if l['boxId']==lid else l for l in scene['layers']]
    new_state = copy.deepcopy(state)
    updated = next(i for i in initial_state(run, scene)['items'] if i['id']==lid)
    sx,sy = item['width']/old['crop']['width'],item['height']/old['crop']['height']
    updated.update(x=item['x']+(layer['crop']['x']-old['crop']['x'])*sx,
                   y=item['y']+(layer['crop']['y']-old['crop']['y'])*sy,
                   width=layer['crop']['width']*sx,height=layer['crop']['height']*sy,
                   z=item['z'],visible=item['visible'],locked=item['locked'],opacity=item['opacity'])
    new_state['items'] = [updated if i['id']==lid else i for i in state['items']]
    assets = {prefix+'/'+f['file']:f['sha256'] for f in result['files']}
    if state.get('sceneRevision'):
        prior = json.loads(local_asset(run,'editor-sources/scenes/'+state['sceneRevision']+'.json').read_bytes())
        assets = {**prior['assets'],**assets}
    revision = save_revision(run, original, scene, assets, state.get('sceneRevision'),state)
    new_state['sceneRevision'] = revision
    return dict(revision=revision, state=new_state, scene=scene, layer=layer)


def mask_context(run, scene, layer):
    materials=[]
    def visit(value):
        if isinstance(value,dict):
            if value.get('mask_file') and value.get('texture'):
                name=str(Path(layer['svg']).parent/value['mask_file'])
                entry=dict(source_box=value['texture']['source_box'],url=name)
                if entry not in materials:
                    materials.append(entry)
            for child in value.values():
                visit(child)
        elif isinstance(value,list):
            for child in value:
                visit(child)
    visit((layer.get('quality') or {}).get('fontRender'))
    alpha=None
    file=local_asset(run,layer['image']).parent/'extraction-alpha.png'
    if file.is_file():
        crop=layer['crop']
        alpha=dict(url=str(file.relative_to(Path(run).resolve())),source_box=[crop['x'],crop['y'],crop['width'],crop['height']])
    return dict(sourceImage=scene['source'],source_sha256=digest(local_asset(run,scene['source']).read_bytes()),materials=materials,alpha=alpha)
