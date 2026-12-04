"""统一运行账本与历史离线补算；原始请求、产物和旧汇总均只读。"""
from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
from uuid import uuid4
from runpy import run_path

# 离线发布也会按文件路径加载冻结版本，始终使用同一快照的重放器。
_replay = run_path(str(Path(__file__).with_name('page_replay.py')))
page_timing, missing_replay = _replay['page_timing'], _replay['empty']

TOKEN_FIELDS = ('input_tokens', 'output_tokens', 'total_tokens', 'cached_input_tokens',
                'cache_write_input_tokens', 'reasoning_output_tokens', 'input_image_tokens',
                'input_text_tokens', 'output_image_tokens', 'output_text_tokens')
PHASES = ('input_prepare', 'crop_prepare', 'planning', 'planning_validation', 'font_lookup',
          'font_download', 'font_search', 'font_candidates', 'text_reconstruction', 'text_render', 'text_layout_repair',
          'geometry_render', 'direct_extract', 'background_render', 'generation_input',
          'generation_description', 'image_generation', 'image_postprocess', 'layer_materialize',
          'compose', 'review_input', 'composite_review', 'repair_description', 'repair_image',
          'repair_text', 'repair_geometry', 'repair_placement', 'restore', 'validation',
          'scene_export', 'export', 'pptx_export', 'report', 'editor_delivery')


def read(file):
    return json.loads(Path(file).read_text())


def timestamp(value):
    return datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp() * 1000 if value else None


def union_ms(records):
    intervals = sorted((timestamp(r['started_at']), timestamp(r['finished_at'])) for r in records
                       if r.get('started_at') and r.get('finished_at'))
    merged = []
    for start, end in intervals:
        if end < start:
            raise ValueError('Negative metadata interval')
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return round(sum(b-a for a, b in merged)) if intervals else None


def tokens(usage):
    usage = usage or {}
    inp = usage.get('input_tokens_details') or usage.get('prompt_tokens_details') or {}
    out = usage.get('output_tokens_details') or usage.get('completion_tokens_details') or {}
    result = dict(input_tokens=usage.get('input_tokens', usage.get('prompt_tokens')),
                  output_tokens=usage.get('output_tokens', usage.get('completion_tokens')),
                  total_tokens=usage.get('total_tokens'),
                  cached_input_tokens=inp.get('cached_tokens', usage.get('cache_read_input_tokens',usage.get('cached_input_tokens',usage.get('prompt_cache_hit_tokens')))),
                  cache_write_input_tokens=inp.get('cache_write_tokens', usage.get('cache_creation_input_tokens',usage.get('cache_write_input_tokens'))),
                  reasoning_output_tokens=out.get('reasoning_tokens', out.get('thinking_tokens')),
                  input_image_tokens=inp.get('image_tokens'), input_text_tokens=inp.get('text_tokens'),
                  output_image_tokens=out.get('image_tokens'), output_text_tokens=out.get('text_tokens'))
    # Anthropic 的 input_tokens 不包含缓存读写；规范化后与 Responses 的总输入口径一致。
    if 'cache_read_input_tokens' in usage or 'cache_creation_input_tokens' in usage:
        if all(usage.get(k) is not None for k in ('input_tokens','cache_read_input_tokens','cache_creation_input_tokens')):
            result['input_tokens'] += usage['cache_read_input_tokens'] + usage['cache_creation_input_tokens']
        else:
            result['input_tokens'] = None
    if result['total_tokens'] is None and all(result[k] is not None for k in ('input_tokens', 'output_tokens')):
        result['total_tokens'] = result['input_tokens'] + result['output_tokens']
    for key, value in result.items():
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0):
            raise ValueError('Invalid token count: ' + key)
    return result


def path_identity(file):
    normalized = re.sub(r'(/generation-\d+)/pages/(\d+)(?=/|$)', r'\g<1>/images/images/\g<2>', str(file))
    normalized = re.sub(r'(/generation-\d+/images/images/\d+)/layers/', r'\g<1>/', normalized)
    normalized = re.sub(r'(/generation-\d+/images/images/\d+)/reviews/', r'\g<1>/composite-review/', normalized)
    parts = Path(normalized).parts
    generation = next((p for p in reversed(parts) if re.fullmatch(r'generation-\d+', p)), None)
    planning = 'traces' in parts or ('planning' in parts and 'raw' in parts)
    index = (parts.index('traces') if 'traces' in parts else parts.index('raw')) if planning else parts.index('images') if 'images' in parts else None
    identity = {'generation': 'planning' if planning else generation}
    if index is not None and len(parts) > index + 2:
        identity.update(dataset=parts[index+1], case_id=parts[index+2])
        if len(parts) > index+3 and re.fullmatch(r'b\d+', parts[index+3]):
            identity['box_id'] = parts[index+3]
    identity['phase'] = ('planning' if planning else 'composite_review' if 'composite-review' in parts
                         else 'repair_description' if 'revisions' in parts else 'generation_description')
    vector = next((re.fullmatch(r'vector-attempt-(\d+)',part) for part in parts if re.fullmatch(r'vector-attempt-(\d+)',part)),None)
    if vector:
        identity.update(phase='vector_repair' if 'revisions' in parts else 'vector_reconstruction',attempt=int(vector[1]))
    elif 'graphic-fallback-review' in parts:
        identity['phase'] = 'graphic_fallback_review'
    elif 'graphic-fallback-contours' in parts:
        identity['phase'] = 'graphic_fallback_contours'
    for part in parts:
        if re.fullmatch(r'round-\d+', part): identity['round'] = int(part[6:])
    match = re.search(r'generation-api-(\d+)', str(file))
    if match: identity['attempt'] = int(match[1])
    return identity


def legacy_request(value, file, kind, config=None):
    config = config or {}
    identity = path_identity(file)
    if kind == 'image_model':
        identity.update(dataset=value.get('dataset'), case_id=value.get('id'), box_id=value.get('boxId'))
        identity['phase'] = 'repair_image' if 'revisions' in Path(file).parts else 'image_generation'
    return {**identity, 'stored_generation':identity.get('generation'), 'generation':None, 'kind': kind, 'record_id': value.get('usageRecordId'),
            'model': value.get('model') or config.get('imageModel' if kind=='image_model' else 'model'),
            'model_source':'response_record' if value.get('model') else 'saved_run_config' if config.get('imageModel' if kind=='image_model' else 'model') else 'unknown', 'returned_model': value.get('returnedModel'),
            'http_status': value.get('httpStatus'), 'provider': value.get('endpoint'), 'status': value.get('status', 'unknown'),
            'request_id': value.get('requestId') or (value.get('transport') or {}).get('requestId'),
            'started_at': value.get('startedAt'), 'finished_at': value.get('finishedAt'),
            'elapsed_ms': value.get('elapsedMs'), 'network_ms': value.get('networkMs'),
            'network_started_at':value.get('requestStartedAt'),
            'queue_ms': value.get('queueMs'), 'usage': value.get('usage'),
            'dispatched': True if (value.get('requestId') or value.get('httpStatus') or value.get('requestStartedAt')) else None,
            'dispatch_evidence': 'legacy_response_or_send' if value.get('httpStatus') or value.get('requestStartedAt') else 'legacy_timing',
            'origin': 'legacy', 'source': str(file)}


def collect(sources):
    records, spans, gaps = [], [], []
    for source in sources:
        source = Path(source).resolve()
        if not source.is_dir():
            gaps.append({'code': 'source_missing', 'source': str(source)})
            continue
        pipeline = source/'pipeline.json'
        if pipeline.exists():
            state = read(pipeline)
            for generation in state.get('generations', []):
                if not (source/generation).is_dir():
                    gaps.append({'code': 'generation_missing', 'source': str(source/generation)})
                elif not (source/generation/'api-timings.json').exists():
                    gaps.append({'code': 'legacy_aggregate_missing', 'source': str(source/generation),
                                 'recovery': 'individual_request_files_scanned'})
        roots = [source/'diagnostics' if (source/'diagnostics').is_dir() else source/'metadata', source/'planning', *sorted(source.glob('generation-*'))]
        if (source/'run.json').exists() or (source/'summary.json').exists(): roots.append(source)
        seen_files = set()
        for root in roots:
            if not root.is_dir(): continue
            run_config=read(root/'run.json') if (root/'run.json').exists() else {}
            config=run_config.get('config',run_config.get('service',{}))
            for directory, dirs, names in os.walk(root):
                dirs[:] = [d for d in dirs if d not in ('cases', 'fonts', 'node_modules', '.venv', '.cache', 'evaluation')]
                for name in sorted(names):
                    file = Path(directory)/name
                    if file in seen_files: continue
                    seen_files.add(file)
                    journal = file.parent.name in ('requests', 'stages', 'gates') and file.parent.parent.name in ('metadata', 'diagnostics')
                    if journal and name.endswith('.json'):
                        value = read(file)
                        value.update(origin='native', source=str(file))
                        (spans if value['kind'] in ('stage','gate_wait') else records).append(value)
                    elif name == 'model-api-timing.json':
                        records.append(legacy_request(read(file), file, 'language_model',config))
                    elif name in ('api-timing.json', 'api-timings.json'):
                        values = read(file)
                        for value in values if isinstance(values, list) else [values]:
                            if isinstance(value.get('atlas'), dict) and 'cell' in value['atlas']:
                                atlas = value['atlas']
                                identity = [value.get(k) for k in ('dataset', 'id', 'boxId', 'startedAt')]
                                identity += [atlas.get('request') or atlas.get('dir'), atlas['cell']]
                                spans.append({'record_id':'atlas-cell-'+hashlib.sha256(json.dumps(identity).encode()).hexdigest(),
                                              'kind':'stage', 'phase':'atlas_cell_processing', 'origin':'legacy', 'source':str(file),
                                              'dataset':value.get('dataset'), 'case_id':value.get('id'), 'box_id':value.get('boxId'),
                                              'atlas_request_id':atlas.get('request'), 'status':value.get('status','unknown'),
                                              'started_at':value.get('startedAt'), 'finished_at':value.get('finishedAt'),
                                              'elapsed_ms':value.get('elapsedMs')})
                            elif not value.get('requestReused'):
                                records.append(legacy_request(value, file, 'image_model',config))
                    elif file.parent.name == 'requests' and file.parent.parent.name == 'usage' and name.endswith('.json'):
                        value = read(file)
                        if value.get('provider') == 'serper':
                            records.append({**value, 'record_id':value.get('metadata_record_id',value['record_id']), 'phase': 'font_search', 'origin': 'legacy', 'source': str(file),
                                            'generation': root.name, 'kind': 'external_service'})
                    elif name == 'font-render.json' and 'previous-run' not in file.parts and 'revisions' not in file.parts:
                        value = read(file)
                        if value.get('elapsedMs') is not None:
                            ident = path_identity(file)
                            signature = json.dumps([ident.get('dataset'),ident.get('case_id'),ident.get('box_id'),value], sort_keys=True)
                            spans.append({**ident, 'stored_generation':ident.get('generation'), 'generation':None, 'phase': 'text_reconstruction', 'kind': 'stage',
                                          'record_id': value.get('metadataRecordId') or 'historical-font-'+hashlib.sha256(signature.encode()).hexdigest(),
                                          'elapsed_ms': value['elapsedMs'], 'status': 'error' if value.get('error') else 'success',
                                          'origin': 'legacy', 'identity_quality': 'content_fingerprint', 'source': str(file)})
                    elif name == 'ledger.json' and file.parent.name == 'composite-review':
                        value = read(file)
                        repairs = value.get('repairs', []) + value.get('rollbacks', [])
                        executions = [execution for repair in repairs for execution in
                                      [*({'issue': repair.get('issue', {}), **old} for old in repair.get('executionHistory', [])), repair]]
                        for repair in executions:
                            if not repair.get('startedAt'): continue
                            ident = path_identity(file)
                            phase = 'repair_'+repair.get('issue', {}).get('action', 'restore')
                            if phase == 'repair_restore': phase = 'restore'
                            start, end = repair['startedAt'], repair.get('finishedAt')
                            signature = json.dumps([ident.get('dataset'),ident.get('case_id'),repair.get('issue',{}).get('layerId'),phase,start])
                            spans.append({**ident, 'stored_generation':ident.get('generation'), 'generation':None, 'kind': 'stage', 'phase': phase, 'started_at': start, 'finished_at': end,
                                          'elapsed_ms': round(timestamp(end)-timestamp(start)) if end else None,
                                          'record_id': repair.get('metadataRecordId') or 'historical-repair-'+hashlib.sha256(signature.encode()).hexdigest(),
                                          'status': repair.get('status'), 'origin': 'legacy', 'source': str(file)})
    return records, spans, gaps


def normalize_timings(records):
    """排除无效时间，保留原值供诊断；未知耗时不补零，也不修改原始账本。"""
    issues = []
    for record in records:
        start, end = record.get('started_at'), record.get('finished_at')
        invalid_interval = bool(start and end and timestamp(end) < timestamp(start))
        negative_fields = [key for key in ('elapsed_ms', 'network_ms', 'queue_ms')
                           if record.get(key) is not None and record[key] < 0]
        if not invalid_interval and not negative_fields:
            continue
        issues.append({'code': 'invalid_metadata_timing', 'record_id': record.get('record_id'),
                       'sources': record.get('sources', [record.get('source')]),
                       'reason': 'finished_before_started' if invalid_interval else 'negative_duration',
                       'actual': {key: record.get(key) for key in
                                  ('started_at', 'finished_at', 'elapsed_ms', 'network_ms', 'queue_ms')}})
        if invalid_interval:
            record['finished_at'] = None
        for key in negative_fields:
            record[key] = None
    return issues


def deduplicate(records):
    groups, aliases, group_keys, conflicts = {}, {}, {}, []
    for value in records:
        keys = []
        if value.get('record_id'): keys.append(('record', value['kind'], value['record_id']))
        if value.get('request_id'): keys.append(('request', value['kind'], value.get('provider'), value['request_id']))
        if value.get('started_at') and not value.get('record_id'):
            keys.append(('time', value['kind'], value.get('dataset'), value.get('case_id'), value.get('box_id'), value['started_at']))
        if not keys: keys = [('source', value['kind'], value['source'])]
        matches = {aliases[k] for k in keys if k in aliases}
        group = min(matches) if matches else len(aliases)
        values = []
        for previous in matches:
            values.extend(groups.pop(previous, []))
            for key in group_keys.pop(previous, set()): aliases[key] = group; keys.append(key)
        groups[group] = values + [value]
        group_keys[group] = set(keys)
        for key in keys: aliases[key] = group
    merged = []
    for values in groups.values():
        # 优先完整终态与原生身份，聚合文件的粗阶段不覆盖逐请求路径的修复阶段。
        values.sort(key=lambda r: (bool(r.get('finished_at')), r.get('origin') == 'native', bool(r.get('usage')),
                                   r.get('phase') in ('repair_image','repair_description','composite_review')))
        result = {}
        usages = [tokens(r.get('usage')) for r in values if r.get('usage')]
        def merge_usage(a,b):
            out=dict(a or {})
            for k,v in (b or {}).items():
                if isinstance(v,dict): out[k]=merge_usage(out.get(k),v)
                elif v is not None: out[k]=v
            return out
        for value in values:
            for key, v in value.items():
                if key=='usage': result[key]=merge_usage(result.get(key),v) or None
                elif v is not None: result[key] = v
        if any(len({u[k] for u in usages if u[k] is not None}) > 1 for k in TOKEN_FIELDS):
            conflicts.append({'code': 'conflicting_usage', 'sources': [r['source'] for r in values]})
            result['usage_conflict'] = True
        result['sources'] = sorted({r['source'] for r in values})
        result.pop('source', None)
        signature = [result.get(k) for k in ('kind','request_id','dataset','case_id','box_id','started_at')]
        if not result.get('request_id') and not result.get('started_at'): signature += result['sources'][:1]
        result.setdefault('record_id', 'legacy-'+hashlib.sha256(json.dumps(signature).encode()).hexdigest())
        merged.append(result)
    return sorted(merged, key=lambda r: (r.get('started_at') or '', r['record_id'])), conflicts


def request_cost(record, prices):
    from decimal import Decimal
    model = record.get('model') or ''
    base = model.split('/')[0]
    rule = prices['models'].get(base)
    result = {'amount':None, 'currency':rule['currency'] if rule else None,
              'status':'unknown', 'reason':None, 'components':{}, 'reference_only':True}
    if record['kind'] == 'external_service':
        result['reason'] = 'external_service_price_missing'
        return result
    if record.get('dispatched') is False:
        return {**result, 'status':'not_dispatched', 'reason':'not_dispatched'}
    if not rule:
        result['reason'] = 'model_price_missing'
        return result
    result.update(price_model=base, channel_match=model==rule['quoted_model'],
                  price_basis=rule['basis'])
    if record.get('usage_conflict') or record.get('coverage') == 'conflict':
        result['reason'] = 'usage_conflict'
        return result
    t = record.get('tokens') or tokens(record.get('usage'))
    def charge(count, rate):
        return Decimal(str(count))*Decimal(str(rate))/Decimal(1000000)
    def component(name, count):
        rate = rule['rates'][name]
        amount = charge(count, rate)
        result['components'][name] = {'tokens':count, 'rate_per_million':rate, 'amount':float(amount)}
        return amount
    if base == 'gpt-6.1-sol':
        keys = ['input_tokens','output_tokens','cached_input_tokens','cache_write_input_tokens']
        if any(t.get(k) is None for k in keys):
            result['reason'] = 'usage_or_cache_breakdown_missing'
            return result
        uncached = t['input_tokens']-t['cached_input_tokens']-t['cache_write_input_tokens']
        if uncached < 0:
            result['reason'] = 'inconsistent_cache_breakdown'
            return result
        amount = sum([component('input',uncached),component('cache_read',t['cached_input_tokens']),
                      component('cache_write',t['cache_write_input_tokens']),component('output',t['output_tokens'])])
        result.update(amount=float(amount), status='reference_estimate', reason=None)
    else:
        keys = ['input_image_tokens','input_text_tokens','output_image_tokens','output_text_tokens']
        if any(t.get(k) is None for k in keys):
            result['reason'] = 'image_sku_usage_missing'
            return result
        if t['output_text_tokens'] != 0:
            result['reason'] = 'text_output_price_missing'
            return result
        details = (record.get('usage') or {}).get('input_tokens_details') or {}
        cached = details.get('cached_tokens_details') or {}
        ci, ct = cached.get('image_tokens'), cached.get('text_tokens')
        # 明确总缓存为零才能补出两类零；缺失缓存字段不能当作未命中。
        if t.get('cached_input_tokens') == 0:
            ci = ct = 0
        image, text = t['input_image_tokens'], t['input_text_tokens']
        output = component('output_image',t['output_image_tokens'])
        if ci is None or ct is None:
            result.update(status='partial_reference_estimate',reason='image_cache_split_missing',
                          lower_bound=float(output+charge(image,rule['rates']['cached_image'])+charge(text,rule['rates']['cached_text'])),
                          upper_bound=float(output+charge(image,rule['rates']['input_image'])+charge(text,rule['rates']['input_text'])))
            return result
        if not (0 <= ci <= image and 0 <= ct <= text):
            result['reason'] = 'inconsistent_cache_breakdown'
            return result
        amount = output + sum([component('cached_image',ci),component('cached_text',ct),
                               component('input_image',image-ci),component('input_text',text-ct)])
        result.update(amount=float(amount), status='reference_estimate', reason=None)
    result['lower_bound'] = result['upper_bound'] = result['amount']
    return result


def cost_summary(requests):
    from decimal import Decimal
    currencies = {}
    for currency in sorted({r['cost']['currency'] for r in requests if r['cost']['currency']}):
        costs = [r['cost'] for r in requests if r['cost']['currency']==currency]
        known = [c for c in costs if c['amount'] is not None]
        bounded = [c for c in costs if c.get('lower_bound') is not None]
        total = lambda rows,key: float(sum(Decimal(str(c[key])) for c in rows)) if rows else None
        currencies[currency] = {'known_amount':total(known,'amount'),
            'known_usage_lower_bound':total(bounded,'lower_bound'), 'known_usage_upper_bound':total(bounded,'upper_bound'),
            'priced_requests':len(known),'bounded_requests':len(bounded),
            'channel_mismatch_requests':sum(c.get('channel_match') is False for c in costs),
            'unknown_requests':len(costs)-len(bounded)}
    return {'amount':None, 'currency':None, 'status':'reference_estimate_only',
            'by_currency':currencies, 'unpriced_requests':sum(r['cost']['amount'] is None and r['cost']['status']!='not_dispatched' for r in requests),
            'reasons':dict(Counter(r['cost']['reason'] for r in requests if r['cost']['reason'])),
            'note':'分币种参考金额；区间只覆盖已知用量，不是全批次上限。未换汇，未应用未知分组倍率，不等于实际扣费。'}


def case_phase(record):
    phase=record['phase']
    return phase+':round_'+str(record.get('round') or 'unknown') if phase=='composite_review' else phase


def apply_pricing(report):
    prices = read(Path(__file__).with_name('pricing.json'))
    requests = report['requests']
    for r in requests:
        r['cost'] = request_cost(r, prices)
    report['pricing'] = prices
    report['summary']['cost'] = cost_summary(requests)
    for phase, group in report['by_phase'].items():
        group['cost'] = cost_summary([r for r in requests if r['phase']==phase])
    for group in report['by_model']:
        group['summary']['cost'] = cost_summary([r for r in requests if r['kind']==group['kind'] and (r.get('model') or 'unknown')==group['model']])
    for key, field in [('by_generation','generation'),('by_execution','execution_id')]:
        for value, group in report[key].items():
            group['cost'] = cost_summary([r for r in requests if (r.get(field) or 'unknown')==value])
    for page in report['pages']:
        rs = [r for r in requests if (r.get('dataset') or '')==page['dataset'] and r.get('case_id')==page['case_id']]
        page['summary']['cost'] = cost_summary(rs)
        for phase, group in page['by_phase'].items():
            group['cost'] = cost_summary([r for r in rs if r['phase']==phase])
        for box, layer in page['layers'].items():
            lr = [r for r in rs if r.get('box_id')==box]
            layer['summary']['cost'] = cost_summary(lr)
            for phase, group in layer['by_phase'].items():
                group['cost'] = cost_summary([r for r in lr if r['phase']==phase])
    case=report.get('case_accounting')
    if case:
        host=case['harness_accounting']
        for r in host['requests']:
            r['cost']=request_cost(r,prices)
        host['summary']['cost']=cost_summary(host['requests'])
        for phase, group in host['by_phase'].items():
            group['cost']=cost_summary([r for r in host['requests'] if r['phase']==phase])
        skill_models=[r for r in requests if r['kind'] in ('language_model','image_model')]
        case['skill_accounting']['summary']['cost']=cost_summary(skill_models)
        grouped=defaultdict(list)
        for r in skill_models:
            if r.get('dispatched') is not False:
                grouped[case_phase(r)].append(r)
        for phase, group in case['skill_accounting']['by_phase'].items():
            group['cost']=cost_summary(grouped[phase])
        case['total']['cost']=cost_summary([*host['requests'],*skill_models])
    return report


def shared_waits(models, gates):
    resources = {resource: [] for resource in ('planning', 'model', 'image', 'render')}
    for model in models:
        resource = 'model' if model['kind'] == 'language_model' else 'image'
        resources[resource].append(model.get('shared_gate') or {})
    for event in gates:
        receipt = event['shared_gate']
        if receipt['resource'] in resources:
            resources[receipt['resource']].append(receipt)
    result = {}
    for resource, receipts in resources.items():
        statuses = Counter(r.get('status', 'unmeasured') for r in receipts)
        measured = [r for r in receipts if r.get('status') in ('admitted','not_configured')
                    and type(r.get('wait_ms')) is int and r['wait_ms'] >= 0]
        result[resource] = {'observations':len(receipts), 'known':len(measured), 'missing':len(receipts)-len(measured),
                            'known_wait_ms':sum(r['wait_ms'] for r in measured) if measured else None,
                            'contended':sum(r.get('contended') is True for r in measured), 'status_counts':dict(statuses)}
    return result


def local_waits(models, gates):
    observations = {'model': [], 'image': [], 'render': []}
    for r in models:
        observations['model' if r['kind'] == 'language_model' else 'image'].append(r)
    observations['render'] = [r for r in gates if r['shared_gate']['resource'] == 'render']
    result = {}
    for resource, rows in observations.items():
        admissions, missing = {}, 0
        for row in rows:
            pool = row.get('local_pool') or {}
            if pool.get('resource') == resource and pool.get('id') and type(pool.get('wait_ms')) is int and pool['wait_ms'] >= 0:
                admissions[pool['id']] = pool['wait_ms']
            else:
                missing += 1
        result[resource] = {'known_admissions':len(admissions), 'missing_records':missing,
                            'known_wait_ms':sum(admissions.values()) if admissions else None}
    return result


def summarize(requests, spans):
    models = [r for r in requests if r['kind'] in ('language_model','image_model')]
    gates = [r for r in spans if r['kind'] == 'gate_wait']
    spans = [r for r in spans if r['kind'] != 'gate_wait']
    covered = [r for r in models if r['coverage'] == 'reported']
    token_totals, field_coverage = {}, {}
    for field in TOKEN_FIELDS:
        known = [r['tokens'][field] for r in models if r['tokens'][field] is not None and not r.get('usage_conflict')]
        token_totals[field] = sum(known) if known else None
        field_coverage[field] = {'reported': len(known), 'missing': len(models)-len(known)}
    durations = lambda rs: sum(r['elapsed_ms'] for r in rs if r.get('elapsed_ms') is not None) if any(r.get('elapsed_ms') is not None for r in rs) else None
    starts = [r['started_at'] for r in requests+spans if r.get('started_at')]
    finishes = [r['finished_at'] for r in requests+spans if r.get('finished_at')]
    start = min(starts,key=timestamp) if starts else None
    finish = max(finishes,key=timestamp) if finishes else None
    return {'request_records': len(requests), 'model_calls': sum(r.get('dispatched') is True for r in models),
            'retry_calls':sum(r.get('is_retry') is True for r in models),
            'retry_classification_unknown':sum(r.get('is_retry') is None for r in models),
            'dispatch_unknown': sum(r.get('dispatched') is None for r in models),
            'dispatch_uncertain': sum(r.get('dispatch_evidence')=='persisted_before_send' and
                                      r.get('status') in ('running','interrupted') for r in models),
            'response_confirmed_calls':sum(bool(r.get('request_id') or r.get('http_status')) for r in models),
            'external_calls': sum(r.get('dispatched') is True for r in requests if r['kind']=='external_service'),
            'request_status': dict(Counter(r.get('status','unknown') for r in requests)),
            'tokens': token_totals, 'token_field_coverage': field_coverage,
            'usage_coverage': dict(Counter(r['coverage'] for r in models)),
            'usage_complete': len(covered)==len(models) and not any(r.get('usage_conflict') for r in models),
            'request_time_sum_ms': durations(requests), 'request_active_union_ms': union_ms(requests),
            'network_time_sum_ms':sum(r['network_ms'] for r in requests if r.get('network_ms') is not None) if any(r.get('network_ms') is not None for r in requests) else None,
            'first_started_at':start,'last_finished_at':finish,
            'observed_span_ms':round(timestamp(finish)-timestamp(start)) if start and finish and timestamp(finish) >= timestamp(start) else None,
            'stage_time_sum_ms': durations(spans), 'stage_active_union_ms': union_ms(spans),
            'stage_records': len(spans), 'stage_status': dict(Counter(r.get('status','unknown') for r in spans)),
            'missing_request_timings': sum(r.get('elapsed_ms') is None for r in requests),
            'missing_stage_intervals': sum(not r.get('started_at') or not r.get('finished_at') for r in spans),
            'shared_gate_waits': shared_waits(models, gates),
            'local_pool_waits': local_waits(models, gates),
            'local_queue_coverage': {'reported':sum(r.get('queue_ms') is not None for r in requests),
                                     'missing':sum(r.get('queue_ms') is None for r in requests)},
            'queue_time_sum_ms': sum(r.get('queue_ms') or 0 for r in requests) if any(r.get('queue_ms') is not None for r in requests) else None,
            'cost': {'amount': None, 'currency': None, 'status': 'pricing_not_configured'}}


def build(sources, closed=False):
    raw, raw_spans, gaps = collect(sources)
    gaps.extend(normalize_timings(raw + raw_spans))
    requests, conflicts = deduplicate(raw)
    spans, span_conflicts = deduplicate(raw_spans)
    gaps.extend(normalize_timings(requests + spans))
    for record in requests + spans:
        if record.get('status') in ('running','started','pending') and closed:
            record['recorded_status'] = record['status']
            record['status'] = 'interrupted'
        if record['kind'] not in ('stage', 'gate_wait'):
            record['tokens'] = tokens(record.get('usage'))
            record['total_tokens_source'] = 'reported' if (record.get('usage') or {}).get('total_tokens') is not None else 'derived_input_plus_output' if record['tokens']['total_tokens'] is not None else 'missing'
            record['coverage'] = ('conflict' if record.get('usage_conflict') else 'not_applicable' if record['kind']=='external_service'
                                  else 'reported' if all(record['tokens'][k] is not None for k in TOKEN_FIELDS[:3])
                                  else 'partial' if any(v is not None for v in record['tokens'].values()) else 'missing')
            if record['coverage'] != 'reported' and record['kind'] != 'external_service':
                record['missing_usage_reason'] = ('interrupted_before_terminal_record' if record.get('status')=='interrupted'
                                                  else 'provider_usage_not_available_or_not_retained')
    previous = {}
    for record in requests:
        if record['kind'] not in ('language_model','image_model') or not record.get('case_id'):
            record['is_retry'] = None
            continue
        key = (record['kind'],record.get('dataset'),record['case_id'],record.get('box_id'),record['phase'],record.get('round'))
        record['is_retry'] = key in previous
        record['previous_request_record_id'] = previous.get(key)
        previous[key] = record['record_id']
    phases = sorted(set(PHASES) | {r['phase'] for r in requests+spans})
    by_phase = {phase: summarize([r for r in requests if r['phase']==phase], [r for r in spans if r['phase']==phase]) for phase in phases}
    for phase, value in by_phase.items():
        value['recording_status'] = 'recorded' if value['request_records'] or value['stage_records'] or any(v['observations'] for v in value['shared_gate_waits'].values()) else 'not_recorded_or_not_executed'
    pages = []
    for dataset, case in sorted({(r.get('dataset') or '',r['case_id']) for r in requests+spans if r.get('case_id')}):
        rs = [r for r in requests if (r.get('dataset') or '',r.get('case_id'))==(dataset,case)]
        ss = [r for r in spans if (r.get('dataset') or '',r.get('case_id'))==(dataset,case)]
        layers = {}
        for box in sorted({r['box_id'] for r in rs+ss if r.get('box_id')}):
            lr, ls = [r for r in rs if r.get('box_id')==box], [r for r in ss if r.get('box_id')==box]
            layers[box] = {'summary':summarize(lr,ls),
                           'by_phase':{phase:summarize([r for r in lr if r['phase']==phase],[r for r in ls if r['phase']==phase])
                                       for phase in sorted({r['phase'] for r in lr+ls})}}
        pages.append({'dataset':dataset,'case_id':case,'summary':summarize(rs,ss),'layers':layers,
                      'by_phase':{phase:summarize([r for r in rs if r['phase']==phase],[r for r in ss if r['phase']==phase])
                                  for phase in sorted({r['phase'] for r in rs+ss})}})
    by_model = []
    for kind, model in sorted({(r['kind'],r.get('model') or 'unknown') for r in requests}):
        rs = [r for r in requests if r['kind']==kind and (r.get('model') or 'unknown')==model]
        by_model.append({'kind':kind,'model':model,'summary':summarize(rs,[])})
    generations = sorted({r.get('generation') or 'unknown' for r in requests+spans})
    executions = sorted({r.get('execution_id') or 'unknown' for r in requests+spans})
    legacy = any(r['origin']=='legacy' for r in requests+spans)
    if legacy: gaps.append({'code':'historical_dispatch_and_local_stage_coverage_unverifiable'})
    result = {'schema_version':1,'generated_at':datetime.now(timezone.utc).isoformat(),
            'sources':[str(Path(p).resolve()) for p in sources], 'closed_snapshot':closed,
            'summary':summarize(requests,spans),'by_phase':by_phase,'by_model':by_model,'pages':pages,
            'by_generation':{g:summarize([r for r in requests if (r.get('generation') or 'unknown')==g],
                                       [r for r in spans if (r.get('generation') or 'unknown')==g]) for g in generations},
            'by_execution':{e:summarize([r for r in requests if (r.get('execution_id') or 'unknown')==e],
                                      [r for r in spans if (r.get('execution_id') or 'unknown')==e]) for e in executions},
            'completeness':{'history_complete':False if legacy or gaps or conflicts else bool(closed),
                            'limitations':gaps+conflicts+span_conflicts,
                            'duplicate_request_copies_removed':len(raw)-len(requests),
                            'note':'已报告量；缺失不是零。首次/补跑按原始请求身份去重，复制资产不新增消耗。'},
            'timing_semantics':{'request_time_sum_ms':'请求累计，含并发重叠；不得当成实际等待时间',
                                'stage_time_sum_ms':'阶段包含子步骤；不得跨阶段相加作为端到端耗时',
                                'active_union_ms':'有起止时间的区间并集；未知结束时间不估算'},
            'requests':requests,'stages':[s for s in spans if s['kind']=='stage'],
            'gate_events':[s for s in spans if s['kind']=='gate_wait']}
    timing=page_timing(sources[0], requests, result['gate_events']) if len(sources)==1 else missing_replay('multiple_source_roots')
    result['reconstruction_timing']=timing
    for page in pages:
        if timing and (len(pages)==1 or timing.get('case_id')==page['case_id']):
            page['reconstruction_timing']=timing
    return apply_pricing(result)


def summary_path(root):
    return (root/'diagnostics' if (root/'diagnostics').is_dir() else root)/'runtime-metadata.json'


def write_metadata(sources, destination, closed=False):
    sources = list(dict.fromkeys(Path(p).resolve() for p in sources))
    destination = Path(destination)
    previous = summary_path(sources[0])
    if previous.exists():
        recorded = read(previous).get('sources', [])
        if recorded and Path(recorded[0]).resolve() == sources[0]:
            sources = list(dict.fromkeys([*sources, *(Path(p).resolve() for p in recorded)]))
    result = build(sources, closed)
    destination.parent.mkdir(parents=True,exist_ok=True)
    temporary = destination.with_name(destination.name+'.'+str(uuid4())+'.tmp')
    temporary.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
    temporary.replace(destination)
    return result
