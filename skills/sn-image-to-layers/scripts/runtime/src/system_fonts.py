"""枚举桌面已安装字面，按需读取命中的独立字体或字体集合成员。"""
import ctypes
import os
import shutil
import struct
import subprocess
import sys
from pathlib import Path

from fontTools.ttLib import TTFont, TTLibError
from font_cache import FONT_SUFFIXES, file_faces, member_bytes


def mac_font_files():
    # Core Text 会一并返回用户启用的补充字体和常规字体目录以外的注册文件。
    cf = ctypes.CDLL('/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation')
    ct = ctypes.CDLL('/System/Library/Frameworks/CoreText.framework/CoreText')
    pointer = ctypes.c_void_p
    cf.CFArrayGetCount.argtypes = [pointer]
    cf.CFArrayGetCount.restype = ctypes.c_long
    cf.CFArrayGetValueAtIndex.argtypes = [pointer, ctypes.c_long]
    cf.CFArrayGetValueAtIndex.restype = pointer
    cf.CFURLGetFileSystemRepresentation.argtypes = [pointer, ctypes.c_bool, pointer, ctypes.c_long]
    cf.CFURLGetFileSystemRepresentation.restype = ctypes.c_bool
    cf.CFRelease.argtypes = [pointer]
    cf.CFRelease.restype = None
    ct.CTFontManagerCopyAvailableFontURLs.restype = pointer
    urls = ct.CTFontManagerCopyAvailableFontURLs()
    if not urls:
        return
    try:
        buffer = ctypes.create_string_buffer(4096)
        for index in range(cf.CFArrayGetCount(urls)):
            url = cf.CFArrayGetValueAtIndex(urls, index)
            if cf.CFURLGetFileSystemRepresentation(url, True, buffer, len(buffer)):
                yield Path(os.fsdecode(buffer.value))
    finally:
        cf.CFRelease(urls)


def installed_files():
    if sys.platform == 'darwin':
        try:
            yield from mac_font_files()
            return
        except (OSError, AttributeError):
            folders = [Path.home()/'Library/Fonts', Path('/Library/Fonts'), Path('/System/Library/Fonts')]
    elif os.name == 'nt':
        import winreg
        directories = [(winreg.HKEY_CURRENT_USER, Path(os.environ['LOCALAPPDATA']) / 'Microsoft/Windows/Fonts'),
                       (winreg.HKEY_LOCAL_MACHINE, Path(os.environ['WINDIR']) / 'Fonts')]
        for hive, folder in directories:
            try:
                with winreg.OpenKey(hive, r'SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts') as key:
                    for i in range(winreg.QueryInfoKey(key)[1]):
                        _, filename, kind = winreg.EnumValue(key, i)
                        if kind in (winreg.REG_SZ, winreg.REG_EXPAND_SZ):
                            yield folder / os.path.expandvars(filename)
            except (FileNotFoundError, PermissionError):
                continue
        return
    else:
        if shutil.which('fc-list'):
            result = subprocess.run(['fc-list', '--format=%{file}\\n'], capture_output=True)
            if result.returncode == 0:
                yield from (Path(os.fsdecode(line)) for line in result.stdout.splitlines() if line)
                return
        folders = [Path.home()/'.fonts', Path(os.environ.get('XDG_DATA_HOME', Path.home()/'.local/share'))/'fonts',
                   *(Path(p)/'fonts' for p in os.environ.get('XDG_DATA_DIRS','/usr/local/share:/usr/share').split(':') if p)]
    for folder in folders:
        yield from (file for file in folder.rglob('*') if file.suffix.lower() in ('.ttf', '.otf', '.ttc', '.otc'))


def registered_names(font, ids=(1, 16, 4, 6)):
    return sorted({name.toUnicode() for name in font['name'].names if name.nameID in ids})


def system_index():
    result = []
    for file in sorted(set(installed_files())):
        if file.suffix.lower() not in FONT_SUFFIXES:
            continue
        try:
            for index, font in file_faces(file):
                entry = {'file': str(file), 'names': registered_names(font)}
                if index is not None:
                    entry['index'] = index
                result.append(entry)
        except (OSError, TTLibError, KeyError, UnicodeError, struct.error):
            # 单个未下载、过期或损坏的系统字面不影响其余已安装字体。
            continue
    return result


def resolve_system(faces, cache, family, weight, style, content, trace):
    from font_resources import cache_font, font_info, matches, missing_characters, normalized
    from font_resources import embedded_license
    from font_embedding_rights import embedding_error
    for face in faces:
        file = Path(face['file'])
        member = face.get('index')
        try:
            with TTFont(file, fontNumber=member if member is not None else -1, lazy=True, recalcTimestamp=False) as font:
                reason = embedding_error(font)
                if reason:
                    if trace is not None:
                        trace.append({'stage': 'system_font', 'file': file.name, 'index': member, 'status': 'embedding_restricted', 'reason': reason})
                    continue
                info = font_info(font)
                # 客户端也可能给出本地化全名或 PostScript 字面名；只接受文件实际登记的名称。
                if normalized(family) not in {normalized(n) for n in info['names']}:
                    info['matching_names'].extend(registered_names(font, (4, 6)))
                if not matches(info, family, weight, style) or missing_characters(info, content):
                    continue
                if member is None:
                    data, filename = file.read_bytes(), file.name
                else:
                    data = member_bytes(font)
                    filename = file.stem + '-' + str(member) + ('.otf' if font.sfntVersion == 'OTTO' else '.ttf')
        except (OSError, TTLibError, KeyError, UnicodeError, struct.error):
            continue
        # 保留字面的原始声明，不为没有外部许可文本的系统字体联网查证。
        url = file.as_uri() + (f'#{member}' if member is not None else '')
        declaration = info['license']['declaration'].encode('utf-8')
        notice, info['license'] = embedded_license(data, declaration, trace)
        return cache_font(cache, family, (filename, data, info, notice, url), 'system')
    return None
