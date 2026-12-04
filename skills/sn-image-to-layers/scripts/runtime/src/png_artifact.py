"""按原始 PNG 字节与同一次运行的 Node 写入端共享文件。"""
import errno
import hashlib
import io
import os
from pathlib import Path
from uuid import uuid4


_LINK_UNAVAILABLE = {errno.EXDEV, errno.EPERM, errno.EACCES, errno.EMLINK, errno.ENOENT,
                     errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS}


def _link_matching(obj, pending, data):
    try:
        os.link(obj, pending)
    except OSError as exc:
        if exc.errno in _LINK_UNAVAILABLE:
            return False
        raise
    if pending.read_bytes() == data:
        return True
    pending.unlink()
    return False


def write_artifact(destination, data):
    file = Path(destination)
    root = os.environ.get('LAYER_METADATA_ROOT')
    pending = file.with_name(file.name + '.' + str(uuid4()) + '.tmp')
    try:
        if (not root or not data.startswith(b'\x89PNG\r\n\x1a\n')
                or not file.parent.resolve().is_relative_to(Path(root).resolve())):
            pending.write_bytes(data)
            pending.replace(file)
            return
        pool = Path(root) / '.png-objects'
        pool.mkdir(exist_ok=True)
        obj = pool / hashlib.sha256(data).hexdigest()
        if not _link_matching(obj, pending, data):
            pending.write_bytes(data)
            try:
                os.link(pending, obj)
            except FileExistsError:
                candidate = pending.with_name(pending.name + '.link')
                try:
                    if _link_matching(obj, candidate, data):
                        candidate.replace(pending)
                    else:
                        # 旧索引损坏时重新发布正确字节，原图层仍可单独追查。
                        os.link(pending, candidate)
                        candidate.replace(obj)
                except OSError as exc:
                    if exc.errno not in _LINK_UNAVAILABLE:
                        raise
                finally:
                    candidate.unlink(missing_ok=True)
            except OSError as exc:
                if exc.errno not in _LINK_UNAVAILABLE:
                    raise
        pending.replace(file)
    finally:
        pending.unlink(missing_ok=True)


def save_png(image, output, **options):
    if hasattr(output, 'write') or Path(output).suffix.lower() != '.png':
        image.save(output, **options)
        return
    stream = io.BytesIO()
    image.save(stream, format='PNG', **options)
    write_artifact(output, stream.getvalue())
