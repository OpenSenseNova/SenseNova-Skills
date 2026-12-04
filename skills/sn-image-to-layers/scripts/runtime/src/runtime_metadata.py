"""跨进程阶段与外部服务记录；每条请求独立原子落盘，不依赖批次正常收尾。"""
import json
import os
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


def now():
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def record(kind, phase, **fields):
    context = {'run_id':os.environ.get('LAYER_RUN_ID'), 'execution_id':os.environ.get('LAYER_EXECUTION_ID'), **json.loads(os.environ.get('LAYER_METADATA_CONTEXT', '{}'))}
    root = fields.pop('root', None) or os.environ.get('LAYER_METADATA_ROOT') or context.pop('root', None)
    context.pop('root', None)
    value = {'schema_version': 1, **context, 'record_id': str(uuid4()), 'kind': kind,
             'phase': phase, 'started_at': now(), 'finished_at': None, 'elapsed_ms': None,
             'status': 'running', **fields}
    start = time.monotonic()

    def save():
        if root:
            journal = Path(root) / 'diagnostics'
            directory = (journal if journal.is_dir() else Path(root) / 'metadata') / ('stages' if kind == 'stage' else 'requests')
            directory.mkdir(parents=True, exist_ok=True)
            file = directory / (value['record_id'] + '.json')
            temporary = file.with_suffix('.' + str(uuid4()) + '.tmp')
            temporary.write_text(json.dumps(value) + '\n')
            temporary.replace(file)

    save()
    try:
        yield value
        if value['status'] == 'running':
            value['status'] = 'success'
    except BaseException as error:
        value.update(status='error', error_type=type(error).__name__)
        raise
    finally:
        value.update(finished_at=now(), elapsed_ms=round((time.monotonic() - start) * 1000))
        save()


def timed(phase):
    from functools import wraps
    def decorate(fn):
        @wraps(fn)
        def wrapped(*args, **kwargs):
            with record('stage', phase):
                return fn(*args, **kwargs)
        return wrapped
    return decorate


def run_root(run):
    run = Path(run).resolve()
    return run.parent if (run.parent / 'pipeline.json').exists() else run


def refresh(run):
    import importlib.util
    file = Path(__file__).resolve().parents[1] / 'metadata.py'
    spec = importlib.util.spec_from_file_location('pipeline_runtime_metadata', file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    root = run_root(run)
    module.write_metadata([root], module.summary_path(root), closed=not (root / '.run-lock.json').exists())
