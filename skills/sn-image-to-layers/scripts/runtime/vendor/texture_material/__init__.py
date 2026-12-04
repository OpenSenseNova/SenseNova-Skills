"""公共材质协议与掩膜补全；不依赖平台、管线运行目录或 Web 框架。"""
from .contract import ALGORITHM, MAX_PIXELS, MAX_SIDE, VERSION, valid_box, valid_material, recipe_key, pattern_attributes
from .engine import propose_mask, sample_source, decode_mask, encode_png
