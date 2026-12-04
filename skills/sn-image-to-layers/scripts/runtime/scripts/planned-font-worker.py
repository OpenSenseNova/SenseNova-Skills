#!/usr/bin/env python3
"""Bounded font resource and layout operations; never performs text recognition."""
import json
import os
import sys
from pathlib import Path

os.environ.setdefault('OPENBLAS_NUM_THREADS', '1')
os.environ.setdefault('OMP_NUM_THREADS', '1')
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from font_resources import FontFailure, font_index, nearby_fonts, resolve_font

request = json.load(sys.stdin)
trace = []
cache = Path(request['system_cache']) if request.get('system_cache') else None
try:
    if request['operation'] == 'index':
        result = font_index(Path(request['root']), cache)
    elif request['operation'] == 'system-index':
        from system_fonts import system_index
        result = system_index()
    elif request['operation'] == 'alternatives':
        result = nearby_fonts(font_index(Path(request['root']), cache), request['family'], request['weight'],
                              request['style'], request.get('content', ''))
    elif request['operation'] == 'emoji':
        from emoji_font import resolve_emoji
        result = resolve_emoji(request['root'], request.get('file'))
    elif request['operation'] == 'resolve':
        result = resolve_font(Path(request['root']), request['family'], request['weight'], request['style'],
                              trace=trace, content=request.get('content', ''),
                              system_faces=request.get('system_faces'), system_cache=cache)
    elif request['operation'] == 'render':
        from text_bounds import render_text_bounds
        from text_effects import load_pattern_tiles
        load_pattern_tiles(request['text'], request.get('textureDir'))
        result = render_text_bounds(request['text'], request['fonts'], request['width'], request['height'],
                                    request['output'], request['window'])
    elif request['operation'] == 'primitives':
        from text_primitives import text_primitives
        result = text_primitives(request['layout'], request['fonts'])
    else:
        raise FontFailure('unknown_font_operation')
    print(json.dumps({'ok': True, 'result': result, 'trace': trace}, ensure_ascii=False))
except (FontFailure, ValueError, OSError) as error:
    print(json.dumps({'ok': False, 'reason': str(error), 'details': getattr(error, 'details', {}), 'trace': trace}))
