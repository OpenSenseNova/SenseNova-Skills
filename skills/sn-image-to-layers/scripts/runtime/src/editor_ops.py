"""将编辑操作归并为既有的 version 2 图层覆盖项。"""
import copy


def apply_operations(state, initial, operations, parts):
    if not isinstance(operations, list) or not 0 < len(operations) <= 50000:
        raise ValueError('无效的编辑操作列表')
    result = copy.deepcopy(state)
    items = {item['id']: item for item in result['items']}
    originals = {item['id']: item for item in initial['items']}
    for op in operations:
        if not isinstance(op, dict):
            raise ValueError('无效操作')
        kind = op['op']
        if kind == 'set_canvas':
            for field in ('background', 'layout', 'canvasWidth', 'canvasHeight'):
                if field in op:
                    result[field] = op[field]
            continue
        target = op['layer']
        item = items[target]
        if kind == 'set_layout':
            for field in ('x', 'y', 'width', 'height'):
                if field in op:
                    item[field] = op[field]
        elif kind == 'set_z':
            item['z'] = op['z']
        elif kind in ('set_visible', 'set_locked', 'set_opacity'):
            item[kind[4:]] = op['value']
        elif kind == 'set_block_text':
            block = op['block']
            if type(block) is not int or not 0 <= block < len(item.get('text', [])):
                raise ValueError('未知文本块')
            entry = item.setdefault('blocks', {}).setdefault(str(block), {})
            if op.get('clear'):
                entry.pop('text', None)
                if not entry:
                    item['blocks'].pop(str(block))
                if not item['blocks']:
                    item.pop('blocks')
            else:
                entry['text'] = op['value']
        elif kind == 'set_text':
            slot = op['slot']
            if type(slot) is not int or not 0 <= slot < len(item.get('text', [])):
                raise ValueError('未知文字片段')
            item['text'][slot] = op['value']
        elif kind in ('set_effect', 'set_style'):
            part = op.get('part')
            block = op.get('block')
            if block is not None:
                if part is not None or type(block) is not int or not 0 <= block < len(item.get('text', [])):
                    raise ValueError('未知文本块')
                entry = item.setdefault('blocks', {}).setdefault(str(block), {})
                group = 'effects' if kind == 'set_effect' else 'style'
                container = entry.setdefault(group, {})
            elif part is not None:
                if kind != 'set_style' or part not in {p['key'] for p in parts[target]['items']}:
                    raise ValueError('未知图形部件')
                if op.get('svgSha256', parts[target]['svgSha256']) != parts[target]['svgSha256']:
                    raise ValueError('图形源版本不匹配')
                item.setdefault('parts', {'svgSha256': parts[target]['svgSha256'], 'styles': {}})
                container = item['parts']['styles'].setdefault(part, {})
            else:
                container = item.setdefault('effects' if kind == 'set_effect' else 'style', {})
            if op.get('clear') is True or (kind == 'set_style' and op['value'] is None):
                container.pop(op['field'], None)
            else:
                container[op['field']] = op['value']
            if block is not None and not container:
                entry.pop(group)
                if not entry:
                    item['blocks'].pop(str(block))
                if not item['blocks']:
                    item.pop('blocks')
            if part is not None and not container:
                item['parts']['styles'].pop(part)
                if not item['parts']['styles']:
                    item.pop('parts')
            if not item.get('effects'):
                item.pop('effects', None)
        elif kind == 'restore':
            scope = op['scope']
            if scope == 'layer':
                item.clear()
                item.update(copy.deepcopy(originals[target]))
            elif scope in ('effects', 'all_parts'):
                item.pop('effects' if scope == 'effects' else 'parts', None)
            elif scope == 'part':
                styles = item.get('parts', {}).get('styles', {})
                styles.pop(op['part'], None)
                if not styles:
                    item.pop('parts', None)
            else:
                raise ValueError('未知还原范围')
        else:
            raise ValueError('未知操作 '+str(kind))
    return result
