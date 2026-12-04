"""字体、来源和许可按内容版本一起发布，扫描器不读取下载中的文件。"""
import errno
import hashlib
import io
import json
import os
import re
import tempfile
import unicodedata
from pathlib import Path
from fontTools.ttLib import TTCollection, TTFont, TTLibError

COLLECTION_SUFFIXES = ('.ttc', '.otc')
FONT_SUFFIXES = ('.ttf', '.otf') + COLLECTION_SUFFIXES


def file_faces(file, collection_data=None):
    if file.suffix.lower() in COLLECTION_SUFFIXES:
        with TTCollection(io.BytesIO(collection_data) if collection_data is not None else file, lazy=True, recalcTimestamp=False) as collection:
            yield from enumerate(collection.fonts)
    else:
        with TTFont(file, lazy=True, recalcTimestamp=False) as font:
            yield None, font


def member_bytes(font):
    output = io.BytesIO()
    font.save(output)
    return output.getvalue()


def project_files(root, section, cache):
    if __package__:
        from .font_embedding_rights import embedding_error
    else:
        from font_embedding_rights import embedding_error
    for source in library_fonts(root, section, include_collections=True):
        if source.suffix.lower() not in COLLECTION_SUFFIXES:
            yield source, source, None
            continue
        # 对同一份集合只解包一次。路径由整个集合的内容决定，运行间可安全复用。
        data = source.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        folder = (cache or root/'.system-fonts') / 'collections' / digest
        try:
            for index, font in file_faces(source, data):
                if embedding_error(font):
                    continue
                extension = '.otf' if font.sfntVersion == 'OTTO' else '.ttf'
                file = folder / (str(index) + extension)
                if not file.is_file():
                    folder.mkdir(parents=True, exist_ok=True)
                    with tempfile.TemporaryDirectory(dir=folder) as temp:
                        staging = Path(temp) / file.name
                        staging.write_bytes(member_bytes(font))
                        os.replace(staging, file)
                yield file, source, index
        except TTLibError:
            continue


def version_directory(family, digest):
    name = unicodedata.normalize('NFKC', family or '').casefold()
    slug = re.sub(r'[\W_]+', '-', name).strip('-')
    slug = slug.encode('utf-8')[:140].decode('utf-8', 'ignore').rstrip('-')
    return (slug or 'unknown-family') + '--' + digest


def library_fonts(root, section, *, include_aliases=False, include_collections=False):
    directory = Path(root) / section
    old, modern = [], []
    suffixes = FONT_SUFFIXES if include_collections else ('.ttf', '.otf')
    for file in sorted(directory.rglob('*')):
        if file.suffix.lower() not in suffixes or not file.is_file():
            continue
        parts = file.relative_to(directory).parts
        if section == 'downloaded' and len(parts) == 2 and re.fullmatch(r'.+--[0-9a-f]{64}', parts[0]):
            modern.append(file)
        else:
            old.append(file)
    if include_aliases or not modern:
        return old + modern

    # 保留旧选字顺序，同 inode 的兼容路径只返回一次，优先交付规范路径。
    def inode(file):
        stat = file.stat()
        return stat.st_dev, stat.st_ino

    canonical = {inode(file): file for file in modern}
    return list(dict.fromkeys([*(canonical.get(inode(file), file) for file in old), *modern]))


def safe_name(name):
    return isinstance(name, str) and name not in ('', '.', '..') and Path(name).name == name and '\\' not in name


def find_pinned_font(root, digest, filename):
    cache = Path(root) / 'downloaded'
    for directory in [*sorted(cache.glob('*--' + digest)), cache / digest]:
        record = directory / 'source.json'
        name = json.loads(record.read_text()).get('filename', filename) if record.is_file() else filename
        if not safe_name(name):
            raise ValueError('invalid_font_cache_filename')
        file = directory / name
        if file.is_file():
            return file
    for file in sorted(cache.glob('*/' + digest[:12] + '/*')):
        if file.suffix.lower() in ('.ttf', '.otf') and hashlib.sha256(file.read_bytes()).hexdigest() == digest:
            return file
    return None


def publish_directory(staging, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.rename(staging, destination)
    except OSError as error:
        if error.errno not in (errno.EEXIST, errno.ENOTEMPTY):
            raise


def publish_font(root, filename, data, provenance, license_files, validate, *, existing_bytes=None):
    root = Path(root)
    digest = hashlib.sha256(data).hexdigest()
    names = [filename, *license_files]
    if any(not safe_name(name) or name in ('source.json', 'origins') for name in names):
        raise ValueError('invalid_font_cache_filename')
    if len(set(names)) != len(names):
        raise ValueError('conflicting_font_cache_filenames')
    family = validate(io.BytesIO(data))['family']
    directory = root / 'downloaded' / version_directory(family, digest)
    saved = {**provenance, 'filename': filename, 'sha256': digest}
    record = json.dumps(saved, sort_keys=True, ensure_ascii=False).encode('utf-8')
    root.mkdir(parents=True, exist_ok=True)

    def write_evidence(staging):
        for name, content in license_files.items():
            (staging / name).write_bytes(content)
        (staging / 'source.json').write_text(record.decode('utf-8'), encoding='utf-8')

    if not directory.is_dir():
        with tempfile.TemporaryDirectory(prefix='.font-download-', dir=root) as temp:
            staging = Path(temp) / 'version'
            staging.mkdir()
            file = staging / filename
            sources = (p for section in ('common', 'downloaded') for p in library_fonts(root, section))
            for source in ([existing_bytes] if existing_bytes is not None else sources):
                if source.stat().st_size != len(data) or source.read_bytes() != data:
                    continue
                try:
                    os.link(source.resolve(), file)
                except OSError as error:
                    if error.errno not in (errno.EXDEV, errno.EMLINK, errno.EPERM, errno.EACCES, errno.ENOTSUP):
                        raise
                break
            if not file.exists():
                file.write_bytes(data)
            if hashlib.sha256(file.read_bytes()).hexdigest() != digest:
                raise ValueError('font_cache_hash_mismatch')
            write_evidence(staging)
            publish_directory(staging, directory)

    primary = json.loads((directory / 'source.json').read_text())
    if not safe_name(primary['filename']):
        raise ValueError('invalid_font_cache_filename')
    file = directory / primary['filename']
    if primary.get('sha256') != digest or hashlib.sha256(file.read_bytes()).hexdigest() != digest:
        raise ValueError('font_cache_hash_mismatch')
    license_name = primary.get('license_filename')
    if license_name and (not safe_name(license_name) or not (directory / license_name).is_file()):
        raise ValueError('font_cache_license_missing')
    if saved == primary and all((directory / n).is_file() and (directory / n).read_bytes() == b for n, b in license_files.items()):
        return file, primary

    # 同一字体从不同来源取得时，保留各自的来源记录和许可原文。
    identity = hashlib.sha256(record)
    for name, content in sorted(license_files.items()):
        identity.update(name.encode() + b'\0' + hashlib.sha256(content).digest())
    relative = Path('origins') / identity.hexdigest()
    evidence = directory / relative
    if not evidence.is_dir():
        with tempfile.TemporaryDirectory(prefix='.font-download-', dir=root) as temp:
            staging = Path(temp) / 'origin'
            staging.mkdir()
            write_evidence(staging)
            publish_directory(staging, evidence)
    if json.loads((evidence / 'source.json').read_text()) != saved or any((evidence / n).read_bytes() != b for n, b in license_files.items()):
        raise ValueError('font_cache_origin_mismatch')
    return file, {**saved, 'evidence_directory': relative.as_posix()}
