"""对公共材质使用最终 SVG 的页面映射，沿用字体隔离和文字间距适配。"""
from png_artifact import save_png
import json
from pathlib import Path
import sys
import xml.etree.ElementTree as ET
from PIL import Image
from texture_asset import raster_text_block
from editor_document import text_blocks

request = json.load(sys.stdin)
root = ET.fromstring(Path(request['svg']).read_bytes())
fonts = {}
for resource in request['fonts']:
    data = (Path(request['folder'])/resource['packaged_file']).read_bytes()
    fonts['font-'+resource['sha256']] = (resource['family'], data)
canvas = Image.new('RGBA', (int(root.get('width')), int(root.get('height'))))
import io
for index in range(len(text_blocks(root))):
    data, (x,y,w,h) = raster_text_block(root, index, fonts, request['folder'], request['folder'])
    canvas.alpha_composite(Image.open(io.BytesIO(data)).convert('RGBA'), (x,y))
save_png(canvas, request['output'], optimize=True)
