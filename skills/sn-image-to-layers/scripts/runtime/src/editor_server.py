"""Serve one generation's editor, persistent drafts and editable PPTX exports."""
from contextlib import contextmanager
import argparse
import gzip
import hashlib
import io
from functools import lru_cache
import os
import re
from datetime import datetime, timezone
import json
import logging
import mimetypes
from pathlib import Path
import secrets
import sys
import tempfile
import threading
from zipfile import ZipFile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urlsplit
from urllib.request import ProxyHandler, build_opener

from PIL import Image

if __package__:
    from .editor_structure import stage_structure
    from .editor_source import stage_source, source_document, mask_context, canonical, digest, local_asset, effective_scene
    from .editor_document import asset, read_drafts, validate_state
    from .editor_pages import EditorPage, asset_version
    from .editor_ops import apply_operations
else:
    from editor_structure import stage_structure
    from editor_source import stage_source, source_document, mask_context, canonical, digest, local_asset, effective_scene
    from editor_document import asset, read_drafts, validate_state
    from editor_pages import EditorPage, asset_version
    from editor_ops import apply_operations

WEB = Path(__file__).resolve().parents[1] / 'web'
LOGGER = logging.getLogger(__name__)
COMPRESSIBLE = {'text/html', 'text/css', 'text/javascript', 'application/json',
                'application/javascript', 'font/ttf', 'font/otf', 'image/svg+xml'}


@lru_cache(maxsize=24)
def preview_png(file, version, edge):
    with Image.open(file) as picture:
        picture.thumbnail((edge, edge), Image.Resampling.LANCZOS)
        if picture.mode not in ('1', 'L', 'LA', 'P', 'RGB', 'RGBA', 'I;16'):
            picture = picture.convert('RGBA' if 'A' in picture.getbands() or 'transparency' in picture.info else 'RGB')
        output = io.BytesIO()
        picture.save(output, format='PNG')
        return output.getvalue()


def verify_editor(server):
    """Probe the running HTTP service before its URL is delivered to the user."""
    host = server.server_address[0]
    host = '127.0.0.1' if host == '0.0.0.0' else host
    base = f'http://{host}:{server.server_port}'
    opener = build_opener(ProxyHandler({}))
    requests = 0

    def fetch(name, content_type):
        nonlocal requests
        try:
            with opener.open(base+'/'+quote(name, safe='/'), timeout=15) as response:
                data = response.read()
                if response.status != 200 or not data or response.headers.get_content_type() != content_type:
                    raise ValueError('Empty response or incorrect content type')
                requests += 1
                return data
        except Exception as error:
            raise ValueError(f'Editor verification failed for {name or "index.html"}: {error}') from error

    if fetch('', 'text/html') != server.entry_html(None):
        raise ValueError('Editor verification failed: incorrect HTML entry point')
    for name in server.ui:
        content_type = mimetypes.guess_type(name)[0] or 'application/octet-stream'
        if fetch(server.ui_prefix + name, content_type) != (WEB/name).read_bytes():
            raise ValueError('Editor verification failed: incorrect UI file '+name)
    rows = json.loads(fetch('api/pages', 'application/json'))['pages']
    if not rows:
        raise ValueError('Editor verification failed: no editable layers')
    # 只完整验证打开页；其余页在切换时按需解析，避免多页运行启动时逐页付整份解析成本。
    opening = next(iter(server.pages.values()))
    for info in rows[1:]:
        server.pages[info['key']].check()
    # 直接准备打开页，缺文件等错误带上具体素材名，而不是只留下 HTTP 400。
    opening.prepare()
    page = json.loads(fetch('api/pages/'+opening.key, 'application/json'))
    items = page['layers']
    if len(items) != opening.info['layerCount'] or {i['boxId'] for i in items} != {i['id'] for i in page['initial']['items']}:
        raise ValueError('Editor verification failed: inconsistent layer data')
    if not items:
        raise ValueError('Editor verification failed: no editable layers')
    assets = {page['source'], *(i['image'] for i in items)}
    if page['fonts']:
        fetch(page['fonts'][0]['url'], 'font/ttf')
    for name in assets:
        try:
            with Image.open(asset(server.run, name)) as picture:
                picture.verify()
        except (OSError, ValueError) as error:
            raise ValueError(f'Invalid editor asset {name}: {error}') from error
    return {'status': 'passed', 'samples': len(rows), 'layers': sum(info['layerCount'] for info in rows),
            'assets': len(assets), 'requests': requests, 'verifiedAt': datetime.now(timezone.utc).isoformat()}


def serve_verified_editor(server):
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        try:
            from .runtime_metadata import record, run_root, refresh
        except ImportError:
            from runtime_metadata import record, run_root, refresh
        with record('stage', 'editor_delivery', root=str(run_root(server.run)), generation=server.run.name):
            verification = verify_editor(server)
        refresh(server.run)
        host = server.server_address[0]
        host = '127.0.0.1' if host == '0.0.0.0' else host
        print(json.dumps({'event': 'editor_ready', 'url': f'http://{host}:{server.server_port}',
                          'run': str(server.run), 'verification': verification}), flush=True)
        thread.join()
    finally:
        server.shutdown()
        thread.join()


class EditorServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, run, font_strategy='common'):
        self.font_strategy = font_strategy
        self.run = Path(run).resolve()
        self.drafts = read_drafts(self.run)
        self.token = secrets.token_urlsafe(24)
        self.lock = threading.RLock()
        self.last_report = None
        self.export_reports = {}
        self.fonts = {}
        self.font_cache = {}
        self.pages = {}
        self.allowed = set()
        names = ['editor.css', *sorted('js/'+p.name for p in (WEB/'js').glob('*.mjs'))]
        self.ui = {name: (WEB/name).read_bytes() for name in names}
        digest = hashlib.sha256()
        for name, data in self.ui.items():
            digest.update(name.encode() + b'\0' + hashlib.sha256(data).digest())
        self.ui_prefix = 'ui/' + digest.hexdigest()[:20] + '/'
        self.html = (WEB/'editor.html').read_text()
        for name in self.ui:
            self.html = self.html.replace(f'"./{name}"', f'"{self.ui_prefix}{name}"')
        # 其余模块与主脚本并行下载，避免主脚本解析完才逐个发现依赖。
        preload = ''.join(f'<link rel="modulepreload" href="{self.ui_prefix}{name}">'
                          for name in names if name.endswith('.mjs'))
        self.html = self.html.replace('</head>', preload+'</head>')

        for entry in json.loads((self.run/'scenes.json').read_text())['scenes']:
            manifest = asset(self.run, entry['manifest'])
            scene = json.loads(manifest.read_text())
            page = EditorPage(self.run, scene, manifest, self.fonts)
            self.pages[page.key] = page
            self.allowed.add(scene['source'])
            for layer in scene['layers']:
                for file in layer.get('textureFiles', []):
                    if not re.fullmatch(r'(?:[\w.-]+/)*textures/[0-9a-f]{64}\.png', file):
                        raise ValueError('无效的纹理路径')
                    self.allowed.add(file)
            self.allowed.update(l['image'] for l in scene['layers'])
        if (self.run/'editor-ops.pending.json').exists():
            with self.write_lock():
                self.drafts = read_drafts(self.run)
                self.finish_audit()
        super().__init__(address, EditorHandler)

    def entry_html(self, sample):
        pages = self.pages.values()
        target = next(iter(pages), None)
        if sample:
            for page in pages:
                identity = [page.info['dataset'], page.info['id']]
                if sample in (page.info['id'], json.dumps(identity, ensure_ascii=False, separators=(',', ':'))):
                    target = page
                    break
        url = 'api/pages?open=' + target.key if target else 'api/pages'
        return self.html.replace('href="api/pages"', f'href="{url}"').encode()

    def index_packet(self):
        with self.lock:
            self.drafts = read_drafts(self.run)
            for page in self.pages.values():
                saved = self.saved(page)
                try:
                    page.use_state(saved['state'] if saved else None)
                except (ValueError, KeyError, OSError):
                    # 单页修订损坏仍允许切页；打开该页时返回具体错误。
                    LOGGER.info('编辑器页面修订读取失败', exc_info=True)
            return {'token':self.token, 'pages':[page.info for page in self.pages.values()],
                    'hasTextures':any(layer.get('textureFiles') for page in self.pages.values() for layer in page.layers.values())}

    def page_packet(self, page):
        with self.lock:
            self.drafts = read_drafts(self.run)
            saved = self.saved(page)
            page.use_state(saved['state'] if saved else None).prepare()
            self.allow_page_assets(page)
            return page.packet(saved)

    def allow_page_assets(self, page):
        for layer in page.layers.values():
            self.allowed.add(layer['image'])
            self.allowed.update(layer.get('textureFiles', []))

    def preview_source(self, page, value):
        packet = self.page_packet(page)
        if value.get('revision') != packet['revision']:
            return {'error':'页面已修改，请刷新后重试'}, 409
        before = packet['state']
        staged = stage_source(self.run, page.original_scene, page.scene, before, value['layer'], value['source'])
        record = dict(page=page.key, base_revision=packet['revision'], base_state_sha256=digest(canonical(before)), state=staged['state'])
        data = canonical(record); candidate = digest(data)
        file = local_asset(self.run, 'editor-sources/candidates/'+candidate+'.json')
        file.parent.mkdir(parents=True, exist_ok=True); file.write_bytes(data)
        self.allowed.add(staged['layer']['image'])
        return dict(candidate=candidate, image=staged['layer']['image'], crop=staged['layer']['crop'], sourceKind=value['source']['kind']), 200

    def preview_structure(self, page, value):
        packet=self.page_packet(page)
        if value.get('revision')!=packet['revision']:
            return {'error':'页面已修改，请刷新后重试'},409
        staged=stage_structure(self.run,page.original_scene,page.scene,packet['state'],value['operation'])
        record=dict(page=page.key,base_revision=packet['revision'],base_state_sha256=digest(canonical(packet['state'])),state=staged['state'])
        data=canonical(record);candidate=digest(data)
        file=local_asset(self.run,'editor-sources/candidates/'+candidate+'.json');file.parent.mkdir(parents=True,exist_ok=True);file.write_bytes(data)
        self.allowed.update(l['image'] for l in staged['scene']['layers'])
        return dict(candidate=candidate,layers=[dict(id=l['boxId'],label=l.get('label',l['boxId']),image=l['image']) for l in staged['scene']['layers']],groups=staged['scene'].get('groups',[])),200

    def font_body(self, digest):
        """同一份字体只压缩一次，后续请求复用按哈希保存的结果。"""
        with self.lock:
            if digest not in self.font_cache:
                self.font_cache[digest] = gzip.compress(self.fonts[digest], 6)
            return self.font_cache[digest]

    @contextmanager
    def write_lock(self):
        # 多个编辑器进程也共享运行目录，通过操作系统锁串行提交草稿和审计日志。
        with self.lock, (self.run/'editor-layout.lock').open('a+b') as lock:
            if os.name == 'nt':
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def saved(self, page):
        return next((s for s in self.drafts['samples'] if (s['dataset'],s['id']) ==
                     (page.info['dataset'],page.info['id'])), None)

    def finish_audit(self):
        pending = self.run/'editor-ops.pending.json'
        if not pending.exists():
            return
        record = json.loads(pending.read_text())
        saved = self.saved(self.pages[record['page']])
        if saved and saved['revision'] == record['revision']:
            # 长度是该事务开始前的日志边界，崩溃后可重写同一条或部分写入的末行。
            with (self.run/'editor-ops.jsonl').open('a+b') as log:
                log.truncate(record.pop('offset'))
                log.write((json.dumps(record, ensure_ascii=False)+'\n').encode())
                log.flush()
                os.fsync(log.fileno())
        pending.unlink()

    def save(self, page, value):
        with self.write_lock():
            self.drafts = read_drafts(self.run)
            self.finish_audit()
            previous = self.saved(page)
            revision = previous['revision'] if previous else 0
            if value.get('revision') != revision:
                return {'error':'其他窗口已修改此图片，请刷新后再编辑'}, 409
            page.use_state(previous['state'] if previous else None).prepare()
            initial = page.base['initial']
            ops = value['operations']
            if len(ops)==1 and ops[0].get('op')=='set_source':
                candidate = ops[0].get('candidate')
                if not isinstance(candidate,str) or not re.fullmatch(r'[0-9a-f]{64}', candidate):
                    raise ValueError('无效源码候选')
                data = local_asset(self.run,'editor-sources/candidates/'+candidate+'.json').read_bytes()
                record = json.loads(data)
                if digest(data)!=candidate or record['page']!=page.key or record['base_revision']!=revision or record['base_state_sha256']!=digest(canonical(previous['state'] if previous else initial)):
                    raise ValueError('源码候选已过期，请重新预览')
                state = record['state']
                page.use_state(state).prepare()
                initial = page.base['initial']
                self.allow_page_assets(page)
            else:
                state = apply_operations(previous['state'] if previous else initial, initial, ops, page.base['graphicParts'])
            state = validate_state(state, initial, page.scene)
            affected = {op.get('layer') for op in ops if op['op'] in ('set_style','set_effect','set_text')}
            for item in state['items']:
                if item['id'] in affected:
                    page.render(item['id'], item, {})
            sample = dict(dataset=page.info['dataset'], id=page.info['id'], state=state, revision=revision+1)
            updated = {'version':1, 'samples':[s for s in self.drafts['samples'] if s is not previous]+[sample]}
            def replace(name, document):
                file = self.run/name
                temp = file.with_suffix('.pending.tmp')
                temp.write_text(json.dumps(document, ensure_ascii=False)+'\n')
                temp.replace(file)
            log = self.run/'editor-ops.jsonl'
            record = dict(page=page.key, dataset=sample['dataset'], id=sample['id'], revision=revision+1,
                          operations=ops, offset=log.stat().st_size if log.exists() else 0)
            replace('editor-ops.pending.json', record)
            replace('editor-layout.json', updated)
            self.drafts = updated
            self.finish_audit()
            return {'revision':revision+1}, 200


class EditorHandler(BaseHTTPRequestHandler):
    # 持久连接让首屏多个模块共用一条 TCP 连接；所有响应都在 send() 里写 Content-Length。
    protocol_version = 'HTTP/1.1'

    def parse_request(self):
        if not super().parse_request():
            return False
        if self.server.server_address[0] in ('127.0.0.1', '::1'):
            hostname = urlsplit('http://' + self.headers.get('Host', '')).hostname
            if hostname not in ('127.0.0.1', 'localhost', '::1'):
                self.send_error(403, 'Invalid editor host')
                return False
        return True

    def log_message(self, *args):
        pass

    def send(self, data, content_type='application/json; charset=utf-8', status=200, headers=None):
        if not isinstance(data, bytes):
            data = json.dumps(data, ensure_ascii=False).encode()
        headers = dict(headers or {})
        encoding = None
        # 字体与页面数据都是可压缩文本；PNG 与 PPTX 已压缩，不再套一层。
        # 调用方已给出压缩后的数据和 Content-Encoding 时（字体按哈希缓存）直接透传。
        if 'Content-Encoding' not in headers and len(data) >= 1024 and \
                'gzip' in self.headers.get('Accept-Encoding', '') and \
                content_type.split(';')[0] in COMPRESSIBLE:
            data = gzip.compress(data, 6)
            encoding = 'gzip'
            headers.setdefault('Vary', 'Accept-Encoding')
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', headers.get('Cache-Control', 'no-store'))
        self.send_header('X-Content-Type-Options', 'nosniff')
        if encoding:
            self.send_header('Content-Encoding', encoding)
        if 'Vary' in headers:
            self.send_header('Vary', headers['Vary'])
        for key, value in headers.items():
            if key not in ('Cache-Control', 'Vary'):
                self.send_header(key, str(value))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        try:
            path = unquote(urlsplit(self.path).path).lstrip('/')
            if path == 'api/pages':
                result = self.server.index_packet()
                key = parse_qs(urlsplit(self.path).query).get('open', [None])[0]
                page = self.server.pages.get(key)
                if page:
                    try:
                        result['openPage'] = self.server.page_packet(page)
                    except (ValueError, KeyError, OSError):
                        # 首张草稿读取失败时仍提供页面列表，正常单页接口会显示错误并允许切页。
                        LOGGER.info('编辑器首张页面预取失败', exc_info=True)
                return self.send(result)
            source_match = re.fullmatch(r'api/pages/([^/]+)/layers/([^/]+)/source',path)
            if source_match and source_match[1] in self.server.pages:
                page = self.server.pages[source_match[1]]
                packet = self.server.page_packet(page)
                layer = page.layers[source_match[2]]
                original = next((l for l in page.original_scene['layers'] if l['boxId']==source_match[2]), None)
                masks = mask_context(self.server.run,page.scene,layer)
                self.server.allowed.update(m['url'] for m in masks['materials'])
                if masks['alpha']: self.server.allowed.add(masks['alpha']['url'])
                return self.send(dict(masks=masks, source=source_document(self.server.run,layer), original=source_document(self.server.run,original) if original else None, revision=packet['revision']))
            if path.startswith('api/pages/'):
                page = self.server.pages.get(path.removeprefix('api/pages/'))
                if not page:
                    return self.send({'error':'Unknown page'}, status=404)
                return self.send(self.server.page_packet(page))
            if path.startswith('fonts/'):
                digest = path.removeprefix('fonts/')
                data = self.server.fonts.get(digest)
                if data is None:
                    return self.send({'error':'Unknown font'}, status=404)
                headers = {'Cache-Control':'public, max-age=31536000, immutable'}
                if 'gzip' in self.headers.get('Accept-Encoding', ''):
                    data = self.server.font_body(digest)
                    headers.update({'Content-Encoding':'gzip', 'Vary':'Accept-Encoding'})
                return self.send(data, 'font/ttf', headers=headers)
            if path == 'api/export/textures':
                return self.export_textures()
            if path == 'api/export/pptx':
                return self.export_pptx()
            if path == 'api/export/report':
                with self.server.lock:
                    export_id = parse_qs(urlsplit(self.path).query).get('export', [None])[0]
                    report = self.server.export_reports.get(export_id) if export_id else self.server.last_report
                return self.send(report or {'error': 'Export a PPTX first'}, status=200 if report else 404)
            if path in ('', 'index.html'):
                sample = parse_qs(urlsplit(self.path).query).get('sample', [None])[0]
                return self.send(self.server.entry_html(sample), 'text/html; charset=utf-8')
            name = path.removeprefix(self.server.ui_prefix)
            if name in self.server.ui:
                headers = {'Cache-Control': 'private, max-age=31536000, immutable'} if name != path else {}
                return self.send(self.server.ui[name], mimetypes.guess_type(name)[0], headers=headers)
            if path in self.server.allowed:
                file = asset(self.server.run, path)
                query = parse_qs(urlsplit(self.path).query)
                version = asset_version(file)
                headers = {'Cache-Control':'private, max-age=31536000, immutable'} if query.get('v') == [version] else {}
                if 'preview' in query:
                    if query['preview'] not in (['160'], ['1024']):
                        raise ValueError('未知预览尺寸')
                    return self.send(preview_png(file, version, int(query['preview'][0])), 'image/png', headers=headers)
                return self.send(file.read_bytes(), mimetypes.guess_type(file.name)[0] or 'application/octet-stream', headers=headers)
            return self.send({'error': 'Not found'}, status=404)
        except (ValueError, KeyError, FileNotFoundError) as error:
            self.send({'error': str(error)}, status=400)
        except Exception as error:
            LOGGER.exception('Editor request failed')
            self.send({'error': str(error)}, status=500)

    def export_textures(self):
        # 按需交付场景登记的原始材质，不重采样、不在运行目录额外保存一份 ZIP。
        output = io.BytesIO()
        materials = {}
        self.server.index_packet()
        with ZipFile(output, 'w') as archive:
            for page in self.server.pages.values():
                saved=self.server.saved(page)
                page.use_state(saved['state'] if saved else None).check()
                for layer in page.layers.values():
                    for file in layer.get('textureFiles', []):
                        data = asset(self.server.run, file).read_bytes()
                        digest = hashlib.sha256(data).hexdigest()
                        if Path(file).stem != digest:
                            raise ValueError('纹理文件校验失败，请检查运行素材')
                        if digest not in materials:
                            name = 'textures/' + digest + '.png'
                            archive.writestr(name, data)
                            materials[digest] = {'file': name, 'sha256': digest, 'layers': []}
                        materials[digest]['layers'].append({
                            'dataset': page.info['dataset'], 'page': page.info['id'],
                            'title': page.info['title'], 'layer': layer['boxId'],
                            'label': layer.get('label', layer['boxId'])})
            if not materials:
                return self.send({'error': '当前结果没有可下载的纹理素材'}, status=404)
            archive.writestr('materials.json', json.dumps(list(materials.values()), ensure_ascii=False, indent=2))
            archive.writestr('使用说明.txt', 'textures 文件夹内是原始材质 PNG，materials.json 标明对应页面和图层。\n'
                'PowerPoint：选中文字 → 设置形状格式 → 文本选项 → 文本填充 → 图片或纹理填充 → 插入图片。\n'
                '如需重复铺满，请启用图片平铺；若需保留原有尺寸、偏移等设置，请复制原文本框再改字。\n'
                '这些是当前结果的源材质，不包含编辑后的文字、蒙版或字体，也不会安装到应用预设纹理图库。\n')
        return self.send(output.getvalue(), 'application/zip', headers={
            'Content-Disposition': 'attachment; filename="image-layer-textures.zip"'})

    def export_pptx(self):
        # 导出链会引入 fontTools.subset、emoji 与字效模块，只在真正导出时加载。
        if __package__:
            from .pptx_export import export_pptx, PptxExportError
        else:
            from pptx_export import export_pptx, PptxExportError
        try:
            with self.server.lock:
                # Snapshot once so simultaneous saves cannot mix slide versions.
                drafts = read_drafts(self.server.run)
            with tempfile.TemporaryDirectory(prefix='layer-editor-pptx-') as folder:
                destination = Path(folder) / 'layers.pptx'
                mode = parse_qs(urlsplit(self.path).query).get('texture_text', ['native'])[0]
                result = export_pptx(self.server.run, destination, drafts=drafts, font_strategy=self.server.font_strategy, texture_text=mode)
                report = json.loads(Path(result['pptxReport']).read_text())
                export_id = secrets.token_urlsafe(12)
                with self.server.lock:
                    self.server.last_report = report
                    self.server.export_reports[export_id] = report
                    if len(self.server.export_reports) > 16:
                        self.server.export_reports.pop(next(iter(self.server.export_reports)))
                return self.send(destination.read_bytes(), 'application/vnd.openxmlformats-officedocument.presentationml.presentation', headers={
                    'Content-Disposition': 'attachment; filename="image-layers.pptx"',
                    'X-Pptx-Status': report['status'], 'X-Pptx-Warnings': len(report['warnings']), 'X-Pptx-Export-Id': export_id})
        except PptxExportError as error:
            LOGGER.exception('PPTX layer export failed: %s', error.context)
            return self.send(error.payload(), status=error.status)
        except (ValueError, KeyError, FileNotFoundError) as error:
            LOGGER.exception('PPTX source validation failed')
            return self.send({'code':'PPTX_SOURCE_INVALID', 'error':'导出失败，请检查已保存的草稿和源素材后重试。'}, status=422)
        except Exception:
            LOGGER.exception('PPTX export failed')
            return self.send({'code':'PPTX_EXPORT_FAILED', 'error':'导出失败，请重试；已保存的编辑结果仍然保留。'}, status=500)

    def write_request(self, render):
        pattern = r'/api/pages/([^/]+)/layers/([^/]+)/(render|source-preview|structure-preview)' if render else r'/api/pages/([^/]+)/draft'
        match = re.fullmatch(pattern, unquote(urlsplit(self.path).path))
        if not match or match[1] not in self.server.pages:
            # 未读请求体的响应必须断开，否则持久连接上的下一个请求会从残缺位置解析。
            self.close_connection = True
            return self.send({'error':'Not found'}, status=404)
        if self.headers.get('X-Editor-Token') != self.server.token:
            self.close_connection = True
            return self.send({'error':'Invalid editor session'}, status=403)
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= 5*1024*1024:
                self.close_connection = True
                return self.send({'error':'Invalid request size'}, status=413)
            value = json.loads(self.rfile.read(length))
            page = self.server.pages[match[1]]
            self.server.page_packet(page)
            if render and match[3]=='structure-preview':
                result,status=self.server.preview_structure(page,value)
                return self.send(result,status=status)
            if render and match[3]=='source-preview':
                result,status = self.server.preview_source(page,{**value,'layer':match[2]})
                return self.send(result,status=status)
            if render:
                return self.send(page.render(match[2], value['item'], value))
            result, status = self.server.save(page, value)
            return self.send(result, status=status)
        except (ValueError, KeyError, TypeError, IndexError) as error:
            self.send({'error':str(error)}, status=400)
        except Exception:
            LOGGER.exception('Editor write failed')
            self.send({'error':'写入失败，请重试'}, status=500)

    def do_POST(self):
        self.write_request(True)

    def do_PUT(self):
        self.write_request(False)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run', type=Path)
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=0)
    parser.add_argument('--pptx-fonts', choices=('full','common','used'), default='common')
    args = parser.parse_args()
    try:
        with EditorServer((args.host, args.port), args.run, args.pptx_fonts) as server:
            serve_verified_editor(server)
    except KeyboardInterrupt:
        pass
    except Exception as error:
        print(json.dumps({'event': 'editor_error', 'error': str(error)}), file=sys.stderr, flush=True)
        sys.exit(1)
