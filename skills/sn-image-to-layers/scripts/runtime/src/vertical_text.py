"""同一竖排文字块的列边界与编辑，复用生成后的字形位置。"""
import copy
from difflib import SequenceMatcher
import re
import xml.etree.ElementTree as ET

SVG = '{http://www.w3.org/2000/svg}'


def vertical_block(node):
    return node.get('data-vertical-block') in ('vertical-lr', 'vertical-rl')


def column_body(column):
    return next(n for n in column.iter() if n.get('aria-label') is not None and n.findall(SVG+'text'))


def block_text(block):
    return '\n'.join(column_body(col).get('aria-label', '') for col in block if col.get('data-vertical-column') == 'true')


def cell_matrix(node):
    match = re.fullmatch(r'matrix\(([^)]+)\)', node.get('transform', ''))
    values = list(map(float, match[1].split())) if match else [1., 0., 0., 1., 0., 0.]
    if len(values) != 6 or values[:4] != [1, 0, 0, 1]:
        raise ValueError('多列文字编辑仅支持直立字形')
    return values


def edit_vertical_block(block, value):
    value = value.replace('\r\n', '\n').replace('\r', '\n')
    original = block_text(block)
    if value == original:
        return
    columns = [n for n in block if n.get('data-vertical-column') == 'true']
    bodies = [column_body(col) for col in columns]
    glyphs = [list(body) for body in bodies]
    source = []
    for i, cells in enumerate(glyphs):
        if i:
            source.append(None)
        for cell in cells:
            text = ''.join(cell.itertext())
            if len(text) != 1:
                raise ValueError('多列文字的源字形必须逐字定位')
            source.append(cell)
    if len(source) != len(original):
        raise ValueError('多列文字的内容与字形映射不一致')
    # 未改字符沿用原字效；新增字符继承邻近字符，不把整块统一成一种样式。
    mapped = [None]*len(value)
    prefix = 0
    while prefix < min(len(original), len(value)) and original[prefix] == value[prefix]:
        mapped[prefix] = source[prefix]
        prefix += 1
    for a, b, size in SequenceMatcher(None, original[prefix:], value[prefix:], autojunk=False).get_matching_blocks():
        mapped[prefix+b:prefix+b+size] = source[prefix+a:prefix+a+size]
    fallback = next(cell for cell in source if cell is not None)
    following = [None]*len(mapped)
    current = next((cell for cell in reversed(source) if cell is not None), fallback)
    for i in range(len(mapped)-1, -1, -1):
        if mapped[i] is not None:
            current = mapped[i]
        following[i] = current
    current = None
    for i, cell in enumerate(mapped):
        if value[i] == '\n':
            current = None
        elif cell is not None:
            current = cell
        elif value[i] != '\n':
            mapped[i] = current if current is not None else following[i]
    positions = [float(col.get('data-column-x')) for col in columns]
    step = positions[-1]-positions[-2] if len(positions)>1 else float(columns[0].get('data-column-width'))*1.2
    step = abs(step) * (1 if block.get('data-vertical-block') == 'vertical-lr' else -1)
    for col in columns:
        block.remove(col)
    offset = 0
    for index, content in enumerate(value.split('\n')):
        template = min(index, len(columns)-1)
        col = copy.deepcopy(columns[template])
        if index >= len(columns):
            shift = step*(index-len(columns)+1)
            col.set('transform', f'translate({shift:g} 0) '+col.get('transform', ''))
            col.set('data-column-x', str(positions[-1]+shift))
        body = column_body(col)
        cells = glyphs[template]
        origins = [cell_matrix(n)[5] for n in cells]
        advance = float(col.get('data-column-step'))
        for cell in list(body):
            body.remove(cell)
        for i, char in enumerate(content):
            node = copy.deepcopy(mapped[offset+i])
            slot = cells[min(i, len(cells)-1)]
            matrix = cell_matrix(slot)
            node.set('x', slot.get('x', '0'))
            matrix[5] = origins[i] if i < len(origins) else origins[-1]+advance*(i-len(origins)+1)
            node.set('transform', 'matrix('+' '.join(f'{v:g}' for v in matrix)+')')
            spans = list(node)
            if len(spans) != 1 or len(spans[0]):
                raise ValueError('多列文字的字形结构不受支持')
            spans[0].text = char
            node.set('{http://www.w3.org/XML/1998/namespace}space', 'preserve')
            body.append(node)
        # 空列保留容器与可编辑槽，不能让下一列覆盖它。
        if not content:
            node = copy.deepcopy(cells[0]); node[0].text = ''
            node.set('data-vertical-empty', 'true')
            body.append(node)
        body.set('aria-label', content)
        block.append(col)
        offset += len(content)+1
    block.set('aria-label', value)
