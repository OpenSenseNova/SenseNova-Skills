"""按页准备一次可编辑源，渲染请求只处理目标图层。"""
import base64
import copy
import hashlib
import json
import threading
from urllib.parse import quote
import xml.etree.ElementTree as ET

if __package__:
    from .editor_source import effective_scene, source_document
    from .editor_font_preview import preview_font
    from .editor_document import editable_content_root, asset, vertical_block, block_text, upright_column, text_blocks, text_slots, initial_state, layer_fonts, verified_flow_lines, validate_state, edit_svg
    from .editor_text_effects import effect_info
    from .editor_graphic_parts import graphic_info, highlight_part
    from .editor_properties import inspect_properties
    from .svg_sanitize import SVG, parse_source, sanitized, remove_font_faces
else:
    from editor_source import effective_scene, source_document
    from editor_font_preview import preview_font
    from editor_document import editable_content_root, asset, vertical_block, block_text, upright_column, text_blocks, text_slots, initial_state, layer_fonts, verified_flow_lines, validate_state, edit_svg
    from editor_text_effects import effect_info
    from editor_graphic_parts import graphic_info, highlight_part
    from editor_properties import inspect_properties
    from svg_sanitize import SVG, parse_source, sanitized, remove_font_faces


def asset_version(file):
    stat = file.stat()
    return f'{stat.st_ino:x}-{stat.st_size:x}-{stat.st_mtime_ns:x}-{stat.st_ctime_ns:x}'


def image_url(name, file):
    return quote(name, safe='/') + '?v=' + asset_version(file)


class EditorPage:
    def __init__(self, run, scene, manifest, fonts):
        self.run, self.scene, self.fonts = run, scene, fonts
        self.original_scene = copy.deepcopy(scene)
        self.source_revision = None
        self.manifest = manifest
        self.scene_hash = hashlib.sha256(manifest.read_bytes()).digest()
        self.folder = manifest.parent
        self.packet_cache = None
        identity = [scene['dataset'], scene['sample_id']]
        self.key = hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:24]
        self.info = dict(key=self.key, dataset=identity[0], id=identity[1], canvas=scene['canvas'],
                         title=scene.get('title') or identity[1], status=scene.get('status'),
                         source=scene['source'], layerCount=len(scene['layers']))
        self.layers = {l['boxId']: l for l in scene['layers']}
        self.lock = threading.Lock()
        self.base = None

    def use_state(self, state):
        revision = state.get('sceneRevision') if state else None
        if revision != self.source_revision:
            with self.lock:
                self.scene = effective_scene(self.run, self.original_scene, state)
                self.layers = {layer['boxId']:layer for layer in self.scene['layers']}
                self.info['layerCount'] = len(self.layers)
                self.source_revision = revision
                self.base = self.packet_cache = None
        return self

    def prepare(self):
        with self.lock:
            data = self.manifest.read_bytes()
            digest = hashlib.sha256(data).digest()
            if digest != self.scene_hash:
                raise ValueError('场景已重新导出，请重新启动编辑器')
            if self.base is None:
                self._load()
        return self

    def check(self):
        """不解析图层的轻量校验：场景未变、层数与素材文件都在。"""
        if hashlib.sha256(self.manifest.read_bytes()).digest() != self.scene_hash:
            raise ValueError('场景已重新导出，请重新启动编辑器')
        if len(self.layers) != self.info['layerCount']:
            raise ValueError('图层数量与场景清单不一致')
        for layer in self.layers.values():
            for name in (layer['image'], layer.get('svg'), layer.get('backgroundReport')):
                if name and not asset(self.run, name).is_file():
                    raise ValueError('缺少图层素材 '+name)
        return self

    def _load(self):
        roots, layers, faces, effects, parts = {}, [], {}, {}, {}
        self.sources = {}
        self.textures = {}
        characters = set()
        previews = {}
        preview_bytes = 0
        scene_svg = self.folder/'scene.svg'
        scene_nodes = {}
        if scene_svg.is_file():
            scene_nodes = {g.get('data-layer-id'): g[0] for g in parse_source(scene_svg.read_text())
                           if g.get('data-layer-id') and len(g)}
        for index, (lid, layer) in enumerate(self.layers.items()):
            kind = layer.get('editableKind', 'transform')
            entry = {k: layer[k] for k in ('boxId','label','pipeline','z_index','image','crop','placement') if k in layer}
            entry['editableKind'] = kind
            source = source_document(self.run, layer)
            entry['sourceKind'] = source['kind'] if source else None
            entry['sourceRevision'] = layer.get('sourceRevision')
            layers.append(entry)
            # 小图随该页一并传输，慢连接不必逐层排队；大图保留独立 URL。
            image = asset(self.run, layer['image'])
            if image.name.lower().endswith('.png') and layer['image'] not in previews:
                size = image.stat().st_size
                if 0 < size <= 8192 and preview_bytes + size <= 131072:
                    previews[layer['image']] = 'data:image/png;base64,' + base64.b64encode(image.read_bytes()).decode('ascii')
                    preview_bytes += size
            if layer['image'] not in previews:
                entry['fullImage'] = image_url(layer['image'], image)
                if image.stat().st_size >= 131072:
                    entry['thumbnail'] = entry['fullImage'] + '&preview=160'
                    entry['screenImage'] = entry['fullImage'] + '&preview=1024'
            if not layer.get('svg') or kind not in ('text','geometry','formula','content'):
                continue
            prefix = f'p{self.key}-{index}-'
            try:
                source = asset(self.run, layer['svg']).read_text()
                root = editable_content_root(parse_source(source), layer)
                roots[lid] = root
                fonts = layer_fonts(self.run, layer, source, self.scene)
                styles = remove_font_faces(root, fonts)
                for alias, (family, data) in fonts.items():
                    digest = alias[5:] if len(alias)==69 and alias.startswith('font-') else hashlib.sha256(data).hexdigest()
                    self.fonts.setdefault(digest, data)
                    declared={n.get('font-style','normal') for n in root.iter() if n.get('font-family')==alias}
                    for style in styles.get(alias) or declared or {'normal'}:
                        faces[(alias, style)] = dict(alias=alias, sha256=digest, family=family, style=style, url='fonts/'+digest)
                shown = None if kind == 'content' or layer.get('sourceRevision') else scene_nodes.get(lid)
                if shown is None:
                    shown = root
                else:
                    remove_font_faces(shown, fonts)
                # 同时验证源与场景片段，防止恶意源借用旧场景预览进入编辑接口。
                urls = {'textures/'+file.rsplit('/',1)[-1]:image_url(file, asset(self.run,file)) for file in layer.get('textureFiles', [])}
                self.textures[lid] = urls
                entry['materials'] = [dict(id=pat.get('id'), width=pat.get('width'), height=pat.get('height'),
                                           url=urls[im.get('href')]) for pat in root.findall('.//{*}pattern')
                                      for im in pat.findall('{*}image') if im.get('href') in urls]
                compact = sanitized(root, prefix, urls)
                for node in root.iter('{'+SVG+'}text'):
                    characters.update(''.join(node.itertext()))
                entry['svg'] = sanitized(shown, prefix, urls) if shown is not root else compact
                self.sources[lid] = (root, verified_flow_lines(source, layer), fonts, prefix)
                if kind in ('text','content'):
                    effects[lid] = effect_info(root)
                    entry['textBlocks'] = []
                    offset = 0
                    for block in text_blocks(root):
                        count = len(list(text_slots(block)))
                        entry['textBlocks'].append(dict(verticalBlock=vertical_block(block), content=block_text(block) if vertical_block(block) else None, column=upright_column(block), slots=list(range(offset, offset + count)),
                            properties=inspect_properties(root, 'text', fonts=fonts, block=block),
                            effects=effect_info(root, block)))
                        offset += count
                if kind == 'geometry':
                    parts[lid] = graphic_info(root)
                    entry['properties'] = inspect_properties(root, kind, fonts=fonts)
            except (ValueError, ET.ParseError) as error:
                entry['warning'] = str(error)
                entry.pop('svg', None)
                self.sources.pop(lid, None)
                roots.setdefault(lid, ET.Element('{'+SVG+'}svg'))
        initial = initial_state(self.run, self.scene, roots)
        self.characters = set(map(chr, range(32, 127))) | characters
        self.face_specs = list(faces.values())
        self.font_packet = None
        source = image_url(self.info['source'], asset(self.run, self.info['source']))
        self.base = dict(groups=copy.deepcopy(self.scene.get('groups',[])),smallImages=previews, **self.info, layers=layers, sourceThumbnail=source+'&preview=160',
                         textEffects=effects, graphicParts=parts, initial=initial)

    def _font_packet(self, state):
        chars = self.characters.union(char for item in state['items'] for text in item.get('text') or [] for char in text)
        chars.update(char for item in state['items'] for override in item.get('blocks', {}).values() for char in override.get('text', ''))
        points = sorted(map(ord, chars))
        characters = ''.join(map(chr, points))
        if self.font_packet and self.font_packet['fontCharacters'] == characters:
            return self.font_packet
        faces = [dict(face) for face in self.face_specs]
        by_hash = {}
        for face in faces:
            digest = face['sha256']
            if digest not in by_hash:
                data = preview_font(self.fonts[digest], points)
                by_hash[digest] = None
                if data:
                    preview_hash = hashlib.sha256(data).hexdigest()
                    self.fonts.setdefault(preview_hash, data)
                    by_hash[digest] = 'fonts/'+preview_hash
            if by_hash[digest]:
                face['previewUrl'] = by_hash[digest]
        self.font_packet = dict(fontCharacters=characters, fonts=faces)
        return self.font_packet

    def packet(self, saved):
        revision = saved['revision'] if saved else 0
        if self.packet_cache is None or self.packet_cache['revision'] != revision:
            state = saved['state'] if saved else self.base['initial']
            if saved:
                validate_state(state, self.base['initial'], self.scene)
            self.packet_cache = {**self.base, **self._font_packet(state), 'state':state, 'revision':revision}
        return self.packet_cache

    def render(self, lid, item, options):
        if lid != item['id'] or lid not in self.sources:
            raise ValueError('该图层无法编辑 SVG')
        layer = self.layers[lid]
        if layer.get('editableKind') not in ('geometry','text','content'):
            raise ValueError('该图层仅支持布局调整')
        base = self.base['initial']
        original = next(i for i in base['items'] if i['id'] == lid)
        validate_state({**base, 'items':[item]}, {**base, 'items':[original]}, {'layers':[layer]})
        root, flow, fonts, prefix = self.sources[lid]
        warnings = []
        root = copy.deepcopy(root)
        block = None
        if options.get('block') is not None:
            index = options['block']
            blocks = text_blocks(root)
            if type(index) is not int or not 0 <= index < len(blocks):
                raise ValueError('未知文本块')
            block = blocks[index]
        root = edit_svg(root, item, flow, warnings, fonts)
        result = {'svg':sanitized(root, prefix, self.textures[lid]), 'warnings':warnings}
        if options.get('inspectProperties'):
            result['properties'] = inspect_properties(root, 'text' if layer['editableKind']=='content' else layer['editableKind'], options.get('highlightPart'), fonts, block)
        if options.get('highlightPart'):
            result['highlightSvg'] = sanitized(parse_source(highlight_part(root, options['highlightPart'])), prefix+'part-', self.textures[lid])
        return result
