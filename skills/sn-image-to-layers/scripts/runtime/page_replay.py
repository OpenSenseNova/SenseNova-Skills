"""按单页的真实依赖与名额持有区间重放一次成功重建。"""
from collections import Counter, defaultdict, deque
import hashlib
import heapq
import json
from pathlib import Path
from uuid import UUID


class Incomplete(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise Incomplete(reason)


def empty(reason, observed=None):
    return {'status':'unavailable', 'reason':reason, 'observed_ms':observed,
            'isolated_ms':None, 'contention_delay_ms':None}


class Pool:
    def __init__(self, limit):
        self.limit = limit
        self.held = set()
        self.queues = defaultdict(deque)
        self.streak = Counter()

    def next(self):
        q = self.queues
        if not any(q.values()):
            return None
        for kind, others in [('review', ('normal','continuation','recovery')),
                             ('recovery', ('normal','continuation')), ('continuation', ('normal',))]:
            if q[kind] and (not any(q[k] for k in others) or self.streak[kind] < 3):
                self.streak[kind] = 0 if kind=='continuation' and not q['normal'] else self.streak[kind]+1
                return q[kind].popleft()
            self.streak[kind] = 0
        return q['normal'].popleft() if q['normal'] else None


def simulate(events, *, schedule_us=None):
    nodes = {e['id']:e for e in events}
    require(len(nodes)==len(events), 'duplicate_event')
    require('start' in nodes and 'finish' in nodes, 'missing_boundary')
    children, remaining = defaultdict(list), {}
    pools, grants, releases = {}, {}, set()
    lag, blocked, retried = {}, Counter(), []
    capacity_changed = False
    def work_time(node):
        # 调额通知只标记配置变化。它可能插在申请与放行之间，不应把排队区间截短。
        seen = set()
        while node['label'] == 'unavailable' and node.get('reason') == 'capacity_changed':
            parents = node['deps']
            require(len(parents) == 1 and parents[0] in nodes and node['id'] not in seen,
                    'invalid_capacity_marker')
            seen.add(node['id'])
            node = nodes[parents[0]]
        return node['us']

    # 分片读取顺序与放行顺序无关。各池以最早放行记录中的额度作为固定参考。
    chronological = sorted(events, key=lambda event: (event['us'], event['id']))
    for e in chronological:
        n, deps = e['id'], e['deps']
        require(type(e['us']) is int and isinstance(deps,list), 'invalid_event')
        require(all(d in nodes for d in deps), 'missing_dependency')
        require(len(deps)==len(set(deps)) and (bool(deps) == (n!='start')), 'invalid_dependency')
        for d in deps:
            children[d].append(n)
        remaining[n] = len(deps)
        require(all(e['us'] >= nodes[d]['us'] for d in deps), 'clock_or_dependency_order')
        elapsed = work_time(e) - max((work_time(nodes[d]) for d in deps), default=e['us'])
        if e['label']=='unavailable':
            if e['reason'] != 'capacity_changed':
                raise Incomplete(e['reason'])
            capacity_changed = True
        if e['label']=='retry_wake':
            retried.append((e.get('kind','model_service'),e['us']-nodes[e['sleep_start']]['us']))
        if e['label']=='grant':
            wait, limit, key, lease = e['wait_us'], e['limit'], e['key'], e['lease']
            require(type(wait) is int and 0<=wait<=elapsed+1000 and type(limit) is int and limit>0, 'invalid_admission')
            require(lease in deps and lease not in grants, 'invalid_lease')
            grants[lease] = e
            if key in pools:
                if limit != pools[key].limit or e.get('epoch') != pools[key].epoch:
                    capacity_changed = True
            else:
                pools[key] = Pool(limit)
                pools[key].epoch = e.get('epoch')
                pools[key].resource = e['resource']
            elapsed=max(0, elapsed-wait)
            if e.get('scope')=='shared':
                blocked[e['resource']]+=wait
        if e['label']=='release':
            require(e['lease'] not in releases,'duplicate_release')
            releases.add(e['lease'])
        lag[n]=elapsed
    require(set(grants)==releases, 'incomplete_lease')
    require({n for n in nodes if nodes[n]['label'] in ('pool_request','shared_request')}==set(grants),'incomplete_admission')
    require(not children['finish'], 'invalid_terminal')
    visited, pending = set(), ['finish']
    while pending:
        n=pending.pop()
        if n not in visited:
            visited.add(n)
            pending.extend(nodes[n]['deps'])
    require(len(visited)==len(nodes),'disconnected_branch')

    # 所有权释放之后才唤醒排队者；同刻事件按采集时的顺序稳定处理。
    ready, times = [], {}
    order={e['id']:i for i,e in enumerate(sorted(events,key=lambda e:e['us']))}
    def schedule(n,t):
        heapq.heappush(ready,(t,order[n],n))
    def complete(n,t):
        times[n]=t
        for child in children[n]:
            remaining[child]-=1
            if remaining[child]==0:
                schedule(child,max(times[d] for d in nodes[child]['deps'])+lag[child])
    schedule('start',0)
    while ready:
        t,_,n=heapq.heappop(ready)
        e=nodes[n]
        if e['label']=='grant':
            pool=pools[e['key']]
            if len(pool.held)>=pool.limit:
                pool.queues[e.get('priority','normal')].append(n)
                continue
            pool.held.add(e['lease'])
        elif e['label']=='release':
            lease=e['lease']
            pool=pools[grants[lease]['key']]
            require(lease in pool.held,'release_before_grant')
            pool.held.remove(lease)
            next_id=pool.next()
            if next_id:
                pool.held.add(nodes[next_id]['lease'])
                complete(next_id,t)
        complete(n,t)
    require(len(times)==len(nodes),'deadlock_or_cycle')
    observed=nodes['finish']['us']-nodes['start']['us']
    rescheduled = capacity_changed or any(blocked.values())
    isolated=times['finish'] if rescheduled else observed
    if schedule_us is not None:
        schedule_us.update(times if rescheduled else {n:e['us']-nodes['start']['us'] for n,e in nodes.items()})
    observed_ms, isolated_ms = round(observed/1000), round(isolated/1000)
    estimate = {'isolated_ms': isolated_ms,
                'capacity_policy': 'first_grant_per_pool' if capacity_changed else 'observed_fixed_limits'}
    if capacity_changed:
        estimate['reference_pools'] = {key: {'resource': pool.resource, 'limit': pool.limit}
                                       for key, pool in pools.items()}
        timing = empty('capacity_changed', observed_ms)
    else:
        timing = {'status':'available','observed_ms':observed_ms,'isolated_ms':isolated_ms,
                  'contention_delay_ms':observed_ms-isolated_ms}
    return {**timing, 'single_case_estimate':estimate,
            'retry_backoff_count':len(retried),'retry_backoff_sum_ms':round(sum(us for _,us in retried)/1000),
            'backoff_by_kind_ms':{k:round(sum(us for kind,us in retried if kind==k)/1000) for k,_ in retried},
            'shared_wait_sum_ms':{r:round(t/1000) for r,t in blocked.items()},'event_count':len(nodes)}


def read_events(source, key):
    require(str(UUID(key))==key,"invalid_timeline_id")
    root=Path(source)
    directory=(root/'diagnostics' if (root/'diagnostics').is_dir() else root/'metadata')/'timelines'/key
    events=[]
    for file in sorted(directory.glob('*.jsonl')):
        header,body=file.read_bytes().split(b'\n',1)
        shard=json.loads(header)
        require(shard['version']==1 and hashlib.sha256(body).hexdigest()==shard['sha256'],'shard_checksum')
        events.extend(json.loads(line) for line in body.splitlines())
    return events


def page_timing(source, requests, gate_events):
    result_file=Path(source)/'result.json'
    if not result_file.is_file():
        return empty('no_completed_result')
    observed=None
    try:
        result=json.loads(result_file.read_bytes())
        key=result.get('page_timeline_id')
        if not key:
            return empty('no_single_page_timeline')
        require(str(UUID(key))==key,'invalid_timeline_id')
        samples=result['samples']
        require(len(samples)==1 and result['status'] in ('completed','needs_attention') and samples[0]['status']=='success','not_successful_single_case')
        events=read_events(source,key)
        boundaries={e['id']:e['us'] for e in events if e['id'] in ('start','finish')}
        if len(boundaries)==2:
            observed=round((boundaries['finish']-boundaries['start'])/1000)
        expected=[]
        for r in [*requests,*gate_events]:
            if r['kind'] not in ('language_model','image_model','gate_wait'):
                continue
            receipt=r.get('shared_gate') or {}
            if receipt.get('status')=='not_configured':
                continue
            require(receipt.get('status')=='admitted' and receipt.get('timeline_lease'),'missing_request_receipt')
            resource={'language_model':'model','image_model':'image'}.get(r['kind'],receipt.get('resource'))
            expected.append((resource,receipt['timeline_lease']))
        actual=[(e['resource'].lower(),e['lease']) for e in events if e['label']=='grant' and e.get('scope')=='shared']
        require(Counter(actual)==Counter(expected),'ledger_admission_mismatch')
        retries=[r for r in requests if r.get('model_retry') and r.get('dispatched') is True]
        network=[r['network_ms'] for r in retries if r.get('network_ms') is not None]
        return {**simulate(events),'case_id':samples[0]['id'],'timeline_id':key,
                'model_retry_calls':len(retries),'model_retry_network_sum_ms':sum(network) if network or not retries else None,
                'missing_retry_network_ms_records':len(retries)-len(network)}
    except Incomplete as exc:
        return empty(str(exc),observed)
    except (ValueError, KeyError, TypeError, AttributeError, IndexError, OverflowError, OSError):
        return empty('incomplete_or_invalid_timeline',observed)
