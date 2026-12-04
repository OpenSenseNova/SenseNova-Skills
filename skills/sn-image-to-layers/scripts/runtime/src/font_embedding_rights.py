"""选用系统字体和导出可编辑 PPTX 共用的 OpenType 嵌入标志检查。"""


def embedding_flags(font):
    table = font['OS/2']
    return table.fsType & 0xF if table.version < 2 else table.fsType


def embedding_error(font):
    flags = embedding_flags(font)
    rights = flags & 14
    if flags & 512:
        return 'Font permits bitmap embedding only'
    if rights and not rights & 8:
        return 'Font does not permit editable embedding'
    return None
