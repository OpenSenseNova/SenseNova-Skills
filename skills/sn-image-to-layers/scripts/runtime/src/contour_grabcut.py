"""规划轮廓 → GrabCut 吸附到实际边缘，输出提取窗口的 alpha。

输入 JSON（argv[1]）：
  source  原图路径
  window  [x, y, w, h]  GrabCut 读取的原图窗口（规划轮廓外扩约 8% 的上下文）
  rough   窗口尺寸的灰度 PNG，规划轮廓渲染结果（255 为轮廓内）
  frame   [x, y, w, h]  输出窗口（原图坐标，位于 window 内）
  output  输出 alpha PNG 路径（frame 尺寸）
  seed    GrabCut 随机种子（kmeans 初始化依赖进程内随机数，固定后结果可复现）
stdout 输出 JSON：status=applied/fallback、reason、iou（结果与规划轮廓的重合度）、seconds。

做法与 migration docs/research/2026-11-18-direct-extract-context-matting.md 13.11–13.12 节“不限形状”方案一致：
规划轮廓内缩 band 为确定前景、外扩 band 之外为确定背景，中间由颜色模型判断；保留全部前景（不填孔、不只取最大块），
4 倍超采样平滑成抗锯齿边缘。窗口最长边超过 1024 时缩小后再割。
"""
import json, sys, time

import numpy as np
from PIL import Image

SS = 4
MAX_SIDE = 1024


def smooth(seg, h, w, cv2):
    big = cv2.resize(seg.astype(np.float32), (w * SS, h * SS), interpolation=cv2.INTER_LINEAR)
    big = cv2.GaussianBlur(big, (0, 0), SS * .75)
    return cv2.resize(((big >= .5) * 255).astype(np.float32), (w, h), interpolation=cv2.INTER_AREA).round().astype(np.uint8)


def refine(spec):
    import cv2
    cv2.setNumThreads(1)
    cv2.setRNGSeed(int(spec.get('seed', 0)) & 0x7fffffff)
    wx, wy, ww, wh = spec['window']
    fx, fy, fw, fh = spec['frame']
    with Image.open(spec['source']) as image:
        win = np.asarray(image.convert('RGB').crop((wx, wy, wx + ww, wy + wh)))
    rough = np.asarray(Image.open(spec['rough']).convert('L'))
    H, W = rough.shape
    band = max(2, int(.04 * max(H, W)) + 2)
    s = min(1.0, MAX_SIDE / max(H, W))
    small, guide = win, rough
    if s < 1:
        size = (max(1, round(W * s)), max(1, round(H * s)))
        small = cv2.resize(win, size, interpolation=cv2.INTER_AREA)
        guide = cv2.resize(rough, size, interpolation=cv2.INTER_AREA)
        band = max(2, int(band * s))
    inside = (guide > 127).astype(np.uint8)
    if not inside.any():
        return None, 'empty_contour'
    k = np.ones((3, 3), np.uint8)
    mask = np.full(inside.shape, cv2.GC_BGD, np.uint8)
    mask[cv2.dilate(inside, k, iterations=band) > 0] = cv2.GC_PR_BGD
    mask[inside > 0] = cv2.GC_PR_FGD
    mask[cv2.erode(inside, k, iterations=band) > 0] = cv2.GC_FGD
    if not (mask == cv2.GC_BGD).any():
        mask[[0, -1], :] = cv2.GC_BGD; mask[:, [0, -1]] = cv2.GC_BGD
    try:
        cv2.grabCut(np.ascontiguousarray(small), mask, None, np.zeros((1, 65)), np.zeros((1, 65)), 4, cv2.GC_INIT_WITH_MASK)
    except cv2.error:
        # 目标过小或过细，内缩后没有确定前景/背景样本
        return None, 'grabcut_init_failed'
    seg = np.isin(mask, (cv2.GC_FGD, cv2.GC_PR_FGD)).astype(np.uint8)
    if s < 1:
        seg = cv2.resize(seg, (W, H), interpolation=cv2.INTER_NEAREST)
    if not seg.any():
        return None, 'empty_result'
    alpha = smooth(seg, H, W, cv2)
    ox, oy = fx - wx, fy - wy
    return alpha[oy:oy + fh, ox:ox + fw], None


def main():
    spec = json.loads(open(sys.argv[1]).read())
    start = time.perf_counter()
    try:
        alpha, reason = refine(spec)
    except ImportError:
        alpha, reason = None, 'opencv_unavailable'
    result = dict(method='grabcut', status='fallback' if alpha is None else 'applied', reason=reason)
    if alpha is not None:
        fx, fy, fw, fh = spec['frame']; wx, wy = spec['window'][:2]
        rough = np.asarray(Image.open(spec['rough']).convert('L'))[fy - wy:fy - wy + fh, fx - wx:fx - wx + fw] > 127
        out = alpha > 127
        union = (rough | out).sum()
        result['iou'] = round(float((rough & out).sum() / union), 4) if union else 0.0
        Image.fromarray(alpha, 'L').save(spec['output'])
    result['seconds'] = round(time.perf_counter() - start, 3)
    print(json.dumps(result))


if __name__ == '__main__':
    main()
