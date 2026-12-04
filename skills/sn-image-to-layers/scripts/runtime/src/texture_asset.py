"""按字节摘要解析运行端生成的小型平铺 PNG。"""
try:
    from .png_artifact import write_artifact
except ImportError:
    from png_artifact import write_artifact
import hashlib
import io
import re
from pathlib import Path
from PIL import Image

TEXTURE_PATH = re.compile(r'textures/([0-9a-f]{64})\.png')


def read_tile(folder, href):
    match = TEXTURE_PATH.fullmatch(href)
    if not match:
        raise ValueError('纹理路径无效')
    file = Path(folder) / href
    if file.stat().st_size > 524288 * 5:
        raise ValueError('纹理超出字节预算')
    data = file.read_bytes()
    if hashlib.sha256(data).hexdigest() != match[1]:
        raise ValueError('纹理内容与摘要不符')
    with Image.open(io.BytesIO(data)) as image:
        if image.format != 'PNG' or max(image.size) > 2048 or image.width*image.height > 524288 or image.is_animated:
            raise ValueError('纹理必须是每边至多 2048、面积至多 524288 像素 的静态 PNG')
        image.verify()
    return data


def raster_text_block(root, block_index, fonts, folder, scratch):
    """使用本次编辑后的 SVG 和已核验字体，单独绘制一个透明文本块。"""
    import base64
    import copy
    import os
    import subprocess
    import tempfile
    import xml.etree.ElementTree as ET
    if __package__:
        from .editor_document import text_blocks, text_advance, svg_attributes
    else:
        from editor_document import text_blocks, text_advance, svg_attributes
    svg = copy.deepcopy(root)
    blocks = text_blocks(svg)
    selected = blocks[block_index]
    parents = {child: parent for parent in svg.iter() for child in parent}
    owner = selected
    faded = False
    while owner is not None:
        faded |= owner.get('data-line-opacity') == 'true' and float(owner.get('opacity',1)) < 1/255
        owner = parents.get(owner)
    for block in blocks:
        if block is not selected:
            parents[block].remove(block)
    visible = set(selected.iter())
    visible.update(n for defs in svg.findall('.//{*}defs') for n in defs.iter())
    for parent in svg.iter():
        for child in list(parent):
            if child not in visible and child.tag.rsplit('}',1)[-1] in ('path','rect','ellipse','circle','polygon','polyline','line'):
                parent.remove(child)
    # librsvg 忽略 word-spacing。对栅格副本显式移动空格后的片段，并保留单词内部塑形。
    font_bytes = {alias:data for alias, (_,data) in fonts.items()}
    font_bytes.update({family:data for family,data in fonts.values()})
    for text in selected.iter('{http://www.w3.org/2000/svg}text'):
        if not any(span.get('word-spacing') for span in text):
            continue
        pen = float(text.get('x',0))
        children = []
        for span in text:
            spacing = span.get('word-spacing','normal')
            word = 0 if spacing=='normal' else float(spacing.removesuffix('px'))
            if 'x' in span.attrib: pen = float(span.get('x'))
            parts = re.findall(r'[ \u00a0]+|[^ \u00a0]+',span.text or '') if word else [span.text or '']
            for part in parts:
                piece = copy.deepcopy(span)
                piece.text = part
                piece.attrib.pop('word-spacing',None)
                piece.set('x',format(pen,'.12g'))
                width = text_advance(piece, svg_attributes(text), font_bytes)
                if width is None:
                    raise ValueError('特效保真导出无法用来源字体测量词间距')
                pen += width
                if part and part[0] in ' \u00a0': pen += len(part)*word
                children.append(piece)
        text[:] = children
    for image in svg.findall('.//{*}pattern/{*}image'):
        tile = read_tile(folder, image.get('href',''))
        image.set('href','data:image/png;base64,' + base64.b64encode(tile).decode())
    with tempfile.TemporaryDirectory(dir=scratch, prefix='.pptx-fonts-') as temp:
        font_dir = Path(temp)
        config = ET.Element('fontconfig')
        ET.SubElement(config, 'dir').text = temp
        ET.SubElement(config, 'cachedir').text = str(font_dir/'cache')
        for index, (alias, (_, data)) in enumerate(fonts.items()):
            file = font_dir / (str(index)+'.ttf')
            write_artifact(file, data)
            match = ET.SubElement(config, 'match', target='scan')
            ET.SubElement(ET.SubElement(match, 'test', name='file'), 'string').text = str(file)
            ET.SubElement(ET.SubElement(match,'edit',name='family',mode='assign'), 'string').text = alias
        conf = font_dir/'fonts.conf'
        ET.ElementTree(config).write(conf,encoding='utf-8')
        for style in svg.findall('.//{*}style'):
            if '@font-face' in (style.text or ''):
                style.text = re.sub(r'@font-face\s*\{[^}]+\}', '', style.text)
        # 包内其它 XML 的默认命名空间与 SVG 不同，显式写根标签，避免依赖全局注册顺序。
        namespace = 'http://www.w3.org/2000/svg'
        for element in svg.iter():
            element.tag = element.tag.removeprefix('{'+namespace+'}')
        svg.set('xmlns',namespace)
        result = subprocess.run([os.environ.get('LAYER_VECTOR_NODE','node'), str(Path(__file__).with_name('vector-render.mjs')), '-', '-'],
                                input=ET.tostring(svg), stdout=subprocess.PIPE, check=True,
                                env={**os.environ, 'FONTCONFIG_FILE':str(conf)})
    image = Image.open(io.BytesIO(result.stdout)).convert('RGBA')
    box = image.getbbox()
    if not box and faded:
        box = (0,0,1,1)
    if not box:
        raise ValueError('纹理文本栅格化为空')
    output = io.BytesIO()
    image.crop(box).save(output,format='PNG',optimize=True)
    x,y,r,b = box
    return output.getvalue(), (x,y,r-x,b-y)


def raster_formula_material(root, selected, folder):
    import base64
    import copy
    import os
    import subprocess
    import xml.etree.ElementTree as ET
    parents = {child:parent for parent in root.iter() for child in parent}
    keep = set(selected.iter()); current = selected
    while current is not None:
        keep.add(current); current = parents.get(current)
    def clone(node):
        result = copy.deepcopy(node)
        if node.tag.rsplit('}',1)[-1] != 'defs' and node is not selected:
            result[:] = [clone(child) for child in node if child in keep or child.tag.rsplit('}',1)[-1] == 'defs']
        return result
    svg = clone(root)
    for image in svg.findall('.//{*}pattern/{*}image'):
        image.set('href','data:image/png;base64,'+base64.b64encode(read_tile(folder,image.get('href'))).decode())
    for element in svg.iter():
        element.tag = element.tag.removeprefix('{http://www.w3.org/2000/svg}')
    svg.set('xmlns','http://www.w3.org/2000/svg')
    result = subprocess.run([os.environ.get('LAYER_VECTOR_NODE','node'),str(Path(__file__).with_name('vector-render.mjs')),'-','-'],
                            input=ET.tostring(svg),stdout=subprocess.PIPE,check=True)
    image = Image.open(io.BytesIO(result.stdout)).convert('RGBA'); bounds=image.getbbox()
    if not bounds: raise ValueError('Empty formula material raster')
    output=io.BytesIO(); image.crop(bounds).save(output,format='PNG',optimize=True)
    x,y,r,b=bounds
    return output.getvalue(),(x,y,r-x,b-y)
