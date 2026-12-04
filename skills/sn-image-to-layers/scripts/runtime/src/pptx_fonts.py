"""将字体封装为 PowerPoint EOT。

PPTX 每个字族只有常规、粗体两档字面。可变字体或缺少粗体字面时，先用字体库中同族的官方静态文件；
没有静态文件时才把可变字体实例化为 400/700。族名保持官方名称，不做斜切、去重叠或改写布局特性。
字体自身的 fsType 不允许可编辑嵌入时，换成字体库里允许嵌入的相近字体（用户 2026-11-27 选定），报告写明替换。
"""
import hashlib
import io
from functools import lru_cache
import re
import struct
import xml.etree.ElementTree as ET
from pathlib import Path
from fontTools.ttLib import TTFont, TTLibError
from fontTools.varLib.instancer import instantiateVariableFont
import uharfbuzz as hb

if __package__:
    from .font_embedding_rights import embedding_error, embedding_flags
    from .font_cache import COLLECTION_SUFFIXES, FONT_SUFFIXES, file_faces, member_bytes
    from .font_coverage import TEXT_UNITS, covers_unit, font_coverage
    from .pptx_font_subset import editable_characters, eligible, reduce_font, subset_payload
else:
    from font_embedding_rights import embedding_error, embedding_flags
    from font_cache import COLLECTION_SUFFIXES, FONT_SUFFIXES, file_faces, member_bytes
    from font_coverage import TEXT_UNITS, covers_unit, font_coverage
    from pptx_font_subset import editable_characters, eligible, reduce_font, subset_payload

P = 'http://schemas.openxmlformats.org/presentationml/2006/main'
R = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
REL = 'http://schemas.openxmlformats.org/package/2006/relationships'
CT = 'http://schemas.openxmlformats.org/package/2006/content-types'


@lru_cache(maxsize=512)
def ligatures_change(data, text):
    # SVG 多片段文字统一关闭连字；只有这段文字在该字体中确实会形成连字时，PowerPoint 的显示才可能不同。
    font = hb.Font(hb.Face(data))
    def shape(features):
        buffer = hb.Buffer()
        buffer.add_str(text)
        buffer.guess_segment_properties()
        hb.shape(font, buffer, features)
        return [info.codepoint for info in buffer.glyph_infos]
    return shape({}) != shape({'liga': False, 'clig': False})


# 禁止可编辑嵌入的字体 → 风格相近、允许嵌入的开源字体（按优先级）。表外的字体按衬线/无衬线、是否含中日韩字符回退。
EMBEDDABLE_SUBSTITUTES = {
    'didot': ['Bodoni Moda', 'Playfair Display'],          # Didone 高反差衬线
    'bodoni72': ['Bodoni Moda', 'Libre Bodoni'],
    'dinalternate': ['Barlow', 'Roboto Condensed'],        # DIN 风格无衬线
    'dincondensed': ['Barlow Condensed', 'Roboto Condensed'],
    'kaitisc': ['LXGW WenKai'],                            # 楷体
    'stkaiti': ['LXGW WenKai'],
    'anton': ['Anton', 'Oswald'],                          # 库中另有 fsType 不限制的 Anton
}
GENERIC_SUBSTITUTES = {('serif', False): ['Noto Serif', 'Noto Serif CJK SC'], ('serif', True): ['Noto Serif CJK SC'],
                       ('sans', False): ['Noto Sans', 'Noto Sans CJK SC'], ('sans', True): ['Noto Sans CJK SC']}


def slot_weight(weight):
    return 700 if weight >= 600 else 400


WEIGHT_NAMES = {100: 'Thin', 200: 'ExtraLight', 300: 'Light', 500: 'Medium', 600: 'SemiBold', 800: 'ExtraBold', 900: 'Black'}


def ribbi(weight):
    # 常规、粗体两档用同一字族的槽位；其余字重按 Office 惯例作为独立字族（如 “… Medium”）的常规字面。
    return round(weight) in (400, 700)


def family_key(name):
    return re.sub(r'[\W_]+', '', name.casefold())


def office_family(font):
    names = font['name']
    name = names.getName(1, 3, 1, 0x409) or names.getName(1, 3, 10, 0x409)
    return name.toUnicode() if name else names.getDebugName(1) or names.getBestFamilyName()


def library_payload(file, member):
    if member is None:
        return file.read_bytes()
    with TTFont(file, fontNumber=member, recalcTimestamp=False) as font:
        return member_bytes(font)


def instance_face(data, weight, italic, strategy, characters):
    # 先裁到全稿字符上界再实例化，CJK 可变字体由数十秒降到约十秒；嵌入时再按实际字符收紧。
    with TTFont(io.BytesIO(data), recalcTimestamp=False) as font:
        cut = strategy != 'full' and characters is not None and eligible(font, strategy)
        if cut:
            reduce_font(font, editable_characters(strategy).union(characters))
        location = {axis.axisTag: axis.defaultValue for axis in font['fvar'].axes}
        axis = next(axis for axis in font['fvar'].axes if axis.axisTag == 'wght')
        location['wght'] = min(axis.maxValue, max(axis.minValue, weight))
        if 'ital' in location:
            location['ital'] = int(italic)
        try:
            static = instantiateVariableFont(font, location, updateFontNames=True)
        except Exception:
            # 没有 STAT 时无法按官方命名表改名，只设置英文名称记录。
            static = instantiateVariableFont(font, location)
            family = font['name'].getBestFamilyName()
            if not ribbi(location['wght']):
                family += ' ' + WEIGHT_NAMES.get(round(location['wght']), f"W{round(location['wght'])}")
            style = ('Bold' if ribbi(location['wght']) and location['wght'] >= 600 else 'Regular') + (' Italic' if static['OS/2'].fsSelection & 1 else '')
            postscript = ''.join(c for c in family if c.isascii() and c.isalnum()) + '-' + style.replace(' ', '')
            for number, value in {1: family, 2: style, 4: family + ' ' + style, 6: postscript}.items():
                table = static['name']
                table.setName(value, number, 3, 1, 0x409)
                # 部分字体同时有 Macintosh 英文记录，Office 读到它时也要得到当前实例的字重名。
                for record in table.names:
                    if record.nameID == number and record.platformID == 1 and record.langID == 0:
                        table.setName(value, number, record.platformID, record.platEncID, record.langID)
            static['name'].removeNames(nameID=16)
            static['name'].removeNames(nameID=17)
        bold, italic = ribbi(location['wght']) and location['wght'] >= 600, bool(static['OS/2'].fsSelection & 1)
        static['OS/2'].usWeightClass = round(location['wght'])
        static['OS/2'].fsSelection = (static['OS/2'].fsSelection & ~97) | (32 if bold else 0) | int(italic) | (0 if bold or italic else 64)
        static['head'].macStyle = (static['head'].macStyle & ~3) | int(bold) | (2 if italic else 0)
        output = io.BytesIO()
        static.save(output)
        return output.getvalue(), cut


def static_face(data, family, bold, italic):
    # 槽位取字面自身的样式位；可变字体在 resolve() 中已换成静态字面。
    with TTFont(io.BytesIO(data)) as font:
        error = embedding_error(font)
        if error: raise ValueError(error)
        flags = font['OS/2'].fsSelection
        slot = 'boldItalic' if flags & 32 and flags & 1 else 'bold' if flags & 32 else 'italic' if flags & 1 else 'regular'
        return data, slot, None


def eot(data):
    # EOT 0x20001：未压缩完整字体；ZIP 负责压缩，保留原始嵌入权限。
    with TTFont(io.BytesIO(data)) as font:
        os2 = font['OS/2']
        panose = bytes(getattr(os2.panose, key) for key in (
            'bFamilyType','bSerifStyle','bWeight','bProportion','bContrast',
            'bStrokeVariation','bArmStyle','bLetterForm','bMidline','bXHeight'))
        ranges = [getattr(os2, 'ulUnicodeRange'+str(i), 0) for i in range(1,5)]
        ranges += [getattr(os2, 'ulCodePageRange'+str(i), 0) for i in range(1,3)]
        header = struct.pack('<4I10sBBIHH7I4I', 0,len(data),0x20001,0,panose,1,
                             int(bool(os2.fsSelection & 1)),os2.usWeightClass,embedding_flags(font),0x504c,
                             *ranges,font['head'].checkSumAdjustment,0,0,0,0)
        for identifier in (1,2,5,4):
            name = office_family(font) if identifier == 1 else font['name'].getDebugName(identifier)
            value = (name or '').encode('utf-16le')
            header += struct.pack('<HH',0,len(value)) + value
        header += struct.pack('<HH',0,0)
        return struct.pack('<I',len(header)+len(data)) + header[4:] + data


class FontEmbedding:
    def __init__(self, strategy='common', deck_characters=None, library=None):
        if strategy not in ('full','common','used'):
            raise ValueError('Unsupported PPTX font strategy')
        self.strategy = strategy
        self.deck_characters = deck_characters
        self.library = Path(library) if library else None
        self.statics = {}
        self.weight_faces = {}
        self.prepared = {}
        self.records = {}
        self.instances = {}

    def library_index(self):
        # 字体库中每个文件的族名、字重、斜体与是否允许嵌入；只在遇到禁止嵌入的字体时建立一次。
        if not hasattr(self, '_library_index'):
            self._library_index = []
            for file in sorted(self.library.rglob('*')) if self.library else []:
                if file.suffix.lower() not in FONT_SUFFIXES or not file.is_file() or '.system-fonts' in file.relative_to(self.library).parts:
                    continue
                try:
                    for member, font in file_faces(file):
                        self._library_index.append((family_key(office_family(font) or ''), font['OS/2'].usWeightClass,
                                                    bool(font['OS/2'].fsSelection & 1), 'fvar' in font, embedding_error(font) is None, file, member))
                except (TTLibError, KeyError, OSError):
                    continue
        return self._library_index

    def embeddable_substitute(self, family, data, weight, italic):
        # 返回 (族名, 字节)；候选须允许可编辑嵌入并覆盖原字体在本稿用到的字符。
        with TTFont(io.BytesIO(data), lazy=True) as font:
            cmap = set(font.getBestCmap() or {})
            panose, klass = font['OS/2'].panose, font['OS/2'].sFamilyClass >> 8
            serif = (panose.bFamilyType == 2 and 2 <= panose.bSerifStyle <= 10) or 1 <= klass <= 7
        needed = cmap & self.deck_characters if self.deck_characters is not None else cmap
        cjk = any(0x3000 <= c <= 0x9FFF or 0xF900 <= c <= 0xFAFF for c in needed)
        candidates = [family, *EMBEDDABLE_SUBSTITUTES.get(family_key(family), []),
                      *GENERIC_SUBSTITUTES[('serif' if serif else 'sans', cjk)]]
        for candidate in dict.fromkeys(candidates):
            files = [entry for entry in self.library_index() if entry[0] == family_key(candidate) and entry[4]]
            # 可变字体视为字重完全匹配；斜体一致优先，其次字重最接近。
            for _, own, slant, variable, _, file, member in sorted(files, key=lambda e: (e[2] != italic, 0 if e[3] else abs(e[1]-weight))):
                payload = library_payload(file, member)
                with TTFont(io.BytesIO(payload), lazy=True) as font:
                    if needed <= set(font.getBestCmap() or {}):
                        return font['name'].getBestFamilyName(), payload
        return None

    def wordart_face(self, base):
        return base

    def layout_face(self, base, kerning=True, ligatures=True, text=None):
        return base

    def official_static(self, family, weight, italic, needed):
        # 字体库按字族目录存放；只打开目录名与字族一致的文件，避免逐个解析整个库。
        name = family_key(family)
        if name not in self.statics:
            self.statics[name] = []
            folders = [folder for section in ('common', 'downloaded') if self.library and (self.library/section).is_dir()
                       for folder in sorted((self.library/section).iterdir()) if family_key(folder.name.split('--')[0]) == name]
            files = [file for folder in folders for file in sorted(folder.rglob('*'))
                     if file.suffix.lower() in ('.ttf', '.otf') and file.is_file()]
            if not hasattr(self, '_collections'):
                self._collections = sorted(file for file in self.library.rglob('*')
                                           if file.suffix.lower() in COLLECTION_SUFFIXES and file.is_file()) if self.library else []
            for file in [*files, *self._collections]:
                try:
                    for member, font in file_faces(file):
                        if ('fvar' not in font and not embedding_error(font)
                                and name in {family_key(office_family(font) or ''), family_key(font['name'].getBestFamilyName() or '')}
                                and (font['OS/2'].usWidthClass == 5 or family_key(office_family(font) or '') == name)):
                            self.statics[name].append((font['OS/2'].usWeightClass, bool(font['OS/2'].fsSelection & 1),
                                                       set(font.getBestCmap() or {}), file, member))
                except TTLibError:
                    continue
        return next(((file, member) for own, slant, cmap, file, member in self.statics[name]
                     if own == weight and slant == italic and needed <= cmap), None)

    def weight_face(self, family, data, weight, italic, variable):
        # 返回 (字节, 来源说明, 是否已预裁字符)；没有官方静态文件且无法实例化时返回 None。
        key = (hashlib.sha256(data).hexdigest(), weight, italic)
        if key not in self.weight_faces:
            with TTFont(io.BytesIO(data), lazy=True) as font:
                needed = set(font.getBestCmap() or {})
            if self.deck_characters is not None:
                needed &= self.deck_characters
            static = self.official_static(family, weight, italic, needed)
            if static:
                file, member = static
                source = {'source': 'official-static', 'file': str(file)}
                if member is not None:
                    source['member'] = member
                self.weight_faces[key] = (library_payload(file, member), source, False)
            elif variable:
                payload, cut = instance_face(data, weight, italic, self.strategy, self.deck_characters)
                self.weight_faces[key] = (payload, {'source': 'instanced', 'wght': weight}, cut)
            else:
                self.weight_faces[key] = None
        return self.weight_faces[key]

    def resolve(self, family, data, weight, italic=False, axes=None, horizontal_scale=1, shear=0):
        source_hash = hashlib.sha256(data).hexdigest() if data else None
        key = (source_hash,family,weight,bool(italic),tuple(sorted((axes or {}).items())),horizontal_scale,shear)
        if key in self.instances: return self.instances[key]
        face = dict(family=family,data=data,bold=weight>=600,italic=bool(italic),originalFamily=family,
                    originalHash=source_hash,requestedWeight=weight,resolvedWeight=None,axes=None,warnings=[],
                    fontPolicy='official-source')
        if data is not None:
            with TTFont(io.BytesIO(data),lazy=True) as font:
                name=font['name'].getBestFamilyName() or family
                tags={axis.axisTag for axis in font['fvar'].axes} if 'fvar' in font else set()
                own_weight,own_italic=font['OS/2'].usWeightClass,bool(font['OS/2'].fsSelection & 1)
                if 'fvar' not in font and font['OS/2'].usWidthClass != 5:
                    name=office_family(font) or name
                restricted=embedding_error(font)
            substitute = self.embeddable_substitute(name, data, weight, bool(italic)) if restricted else None
            if substitute:
                # 字体许可禁止可编辑嵌入：原生文字改用允许嵌入的相近字体，外观以替换字体为准。
                replaced = dict(self.resolve(substitute[0], substitute[1], weight, italic, axes, horizontal_scale, shear))
                replaced.update(substitutedFrom=name, substitutionReason=restricted,
                                warnings=replaced['warnings']+[f'Font {name} does not permit editable embedding ({restricted}); '
                                                               f'native text uses embeddable {substitute[0]} instead'])
                self.instances[key] = replaced
                return replaced
            # 可变字体或缺粗体字面时换成 400/700 静态字面，PPTX 的常规、粗体槽才有对应字形；
            # 其他字重（300、500、600、800 等）取同字重的官方静态文件或实例，作为独立字族嵌入。
            exact=not ribbi(weight) and own_weight!=weight
            if not restricted and ('wght' in tags or (weight>=600 and own_weight<600) or exact):
                found=self.weight_face(name,data,slot_weight(weight) if ribbi(weight) else weight,
                                       own_italic or (bool(italic) and 'ital' in tags),'wght' in tags)
                if found:
                    face.update(data=found[0],weightFace=found[1],preSubset=found[2])
            with TTFont(io.BytesIO(face['data']),lazy=True) as font:
                resolved=font['OS/2'].usWeightClass
                intrinsic_bold=bool(font['OS/2'].fsSelection & 32)
                if 'fvar' not in font:
                    name=office_family(font) or name
                face.update(family=name,originalFamily=name,resolvedWeight=resolved)
                face['bold']=intrinsic_bold or (weight>=600 and resolved<600)
                if 'fvar' in font:
                    face['variableSource']=True
                    face['requestedAxes']={**(axes or {}),'wght':weight}
                    face['warnings'].append('Official variable font without a weight axis or embedding rights retained as is; PPTX cannot encode its variation axes. Verify in PowerPoint/WPS.')
                elif abs(resolved-weight) >= 200:
                    synthetic = ' with synthesized bold' if face['bold'] and not intrinsic_bold else ''
                    face['warnings'].append(f'Font weight {weight:g} requested; PowerPoint face has weight {resolved:g}{synthetic}')
        if horizontal_scale != 1 or shear != 0:
            face['textTransform']={'horizontalScale':horizontal_scale,'shear':shear,'applied':False}
            face['warnings'].append('Official source font retained; SVG shear/horizontal glyph scaling is not baked into a custom font. Native textbox placement and rotation remain editable; glyph shape may differ.')
        self.instances[key]=face
        return face

    def add(self, family, data, bold, italic, slide, layer, face=None, text=''):
        source_hash = hashlib.sha256(data).hexdigest() if data else None
        key = (source_hash, family, bool(bold), bool(italic))
        if key not in self.prepared:
            try:
                if data is None:
                    raise ValueError('Source font bytes are unavailable')
                payload, slot, axes = static_face(data, family, bold, italic)
                self.prepared[key] = (payload, slot, axes, None)
            except (ValueError, TTLibError) as error:
                self.prepared[key] = (None, 'boldItalic' if bold and italic else 'bold' if bold else 'italic' if italic else 'regular', None, str(error))
        payload, slot, axes, error = self.prepared[key]
        record = self.records.setdefault((family, slot), {'sources': {}, 'uses': [], 'units': set(), 'weights': []})
        source = record['sources'].setdefault(source_hash, {'sourceHash': source_hash, 'payload': payload, 'reason': error,
                                                            'axes': axes, 'uses': []})
        record['units'].update(TEXT_UNITS.findall(text))
        if face:
            source['preSubset'] = face.get('preSubset', False)
            source.update({k:face[k] for k in ('originalFamily','originalHash','resolvedWeight','axes','textTransform',
                          'variableSource','weightFace','substitutedFrom','substitutionReason') if k in face})
            source['fontPolicy'] = 'official-source'
            if face['requestedWeight'] not in record['weights']:
                record['weights'].append(face['requestedWeight'])
        use = {'slide':slide,'layer':layer}
        for uses in (record['uses'], source['uses']):
            if use not in uses:
                uses.append(use)

    @staticmethod
    def select_source(sources, units):
        selected = next(iter(sources.values()))
        if len(sources) == 1:
            return selected
        best_count = -1
        for source in sources.values():
            if source['payload'] is None:
                continue
            with TTFont(io.BytesIO(source['payload']), lazy=True) as font:
                coverage = font_coverage(font)
            count = sum(covers_unit(coverage, unit) for unit in units)
            if count > best_count:
                selected, best_count = source, count
                if count == len(units):
                    break
        return selected

    def write(self, parts, presentation, relationships, content):
        fonts = ET.Element('{'+P+'}embeddedFontLst')
        families, assets, warnings = {}, [], []
        for (family, slot), record in sorted(self.records.items()):
            sources = record['sources']
            source = self.select_source(sources, record['units'])
            payload = source['payload']
            characters = {char for unit in record['units'] for char in unit}
            info = {k:v for k,v in source.items() if k not in ('payload','uses','preSubset')}
            info.update(family=family, slot=slot, uses=record['uses'], status='embedded' if payload else 'not_embedded',
                        subset=False, strategy=self.strategy, usedCharacters=len(characters))
            if record['weights']:
                info['requestedWeights'] = record['weights']
            conflicts = [key for key in sources if key != source['sourceHash']]
            if conflicts:
                info['conflictingSources'] = conflicts
                info['conflictingUses'] = [use for use in record['uses']
                                           if any(use in sources[key]['uses'] for key in conflicts)]
            if payload:
                payload, info['subset'], info['coveredCharacters'] = subset_payload(
                    payload, self.strategy, characters, source.get('preSubset', False))
                number = len(assets)+1
                name = f'ppt/fonts/font{number}.fntdata'; rid = f'embeddedFont{number}'
                parts[name] = eot(payload)
                ET.SubElement(content,'{'+CT+'}Override',PartName='/'+name,ContentType='application/x-fontdata')
                ET.SubElement(relationships,'{'+REL+'}Relationship',Id=rid,Type=R+'/font',Target='fonts/'+name.rsplit('/',1)[1])
                if family not in families:
                    families[family] = ET.SubElement(fonts,'{'+P+'}embeddedFont')
                    ET.SubElement(families[family],'{'+P+'}font',typeface=family)
                ET.SubElement(families[family],'{'+P+'}'+slot,{'{'+R+'}id':rid})
                info.update(part=name,bytes=len(parts[name]),fontHash=hashlib.sha256(payload).hexdigest())
            else:
                for use in record['uses']:
                    warnings.append({**use,'message':f"Font not embedded: {family} ({slot}): {source['reason']}"})
            if payload and conflicts:
                for use in info['conflictingUses']:
                    warnings.append({**use,'message':f"Font files differ for {family} ({slot}); this layer references a different source than the font embedded for this slot"})
            assets.append(info)
        if len(fonts):
            # 字面和清单按 PresentationML 顺序写入，避免 Office 修复文件。
            order = {'font':0,'regular':1,'bold':2,'italic':3,'boldItalic':4}
            for entry in fonts:
                entry[:] = sorted(entry,key=lambda child:order[child.tag.split('}')[-1]])
            later = {'custShowLst','photoAlbum','custDataLst','kinsoku','defaultTextStyle','modifyVerifier','extLst'}
            index = next((i for i,c in enumerate(presentation) if c.tag.split('}')[-1] in later),len(presentation))
            presentation.insert(index,fonts)
            presentation.set('embedTrueTypeFonts','1'); presentation.set('saveSubsetFonts','1' if any(a['subset'] for a in assets) else '0')
        return assets, warnings
