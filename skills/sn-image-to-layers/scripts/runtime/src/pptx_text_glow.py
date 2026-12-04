"""以 SVG 的真实字形 alpha 拟合原生 glow；不把临时掩膜写入 PPTX。"""
import copy
import io
import math

import numpy as np
from PIL import Image

SVG = 'http://www.w3.org/2000/svg'


def shadow_key(shadow):
    return (shadow['color'].upper(), float(shadow.get('blur_px', 0)),
            float(shadow.get('spread_px', 0)), float(shadow.get('opacity', 1)),
            float(shadow.get('offset_x_px', 0)), float(shadow.get('offset_y_px', 0)))


def fit_alpha(raw, blur, spread):
    from scipy.ndimage import distance_transform_edt, gaussian_filter, maximum_filter
    from scipy.optimize import least_squares

    yy, xx = np.where(raw > 0)
    if not len(xx):
        return dict(radius_px=0, opacity=0)
    pad = max(45, math.ceil(blur*3+spread))
    mask = np.pad(raw[yy.min():yy.max()+1, xx.min():xx.max()+1], pad)
    expanded = maximum_filter(mask, size=2*math.ceil(spread)+1, mode='constant') if spread else mask
    target = gaussian_filter(expanded, sigma=blur/2, mode='constant') if blur else expanded
    distance = np.maximum(0, distance_transform_edt(mask < .5)-.5)
    y, x = np.indices(mask.shape)
    select = (mask < .01) & (distance <= max(35, blur*3+spread)) & (target > 1/255)
    train, test = select & ((x+y) % 3 != 0), select & ((x+y) % 3 == 0)
    if not train.any():
        return dict(radius_px=0, opacity=0)

    def model(radius, opacity):
        u = np.clip(distance/radius, 0, 1)
        return np.where(u < .5, 1-2*u*u, 2*(1-u)**2)*opacity

    best = least_squares(lambda p: (model(*p)-target)[train], [max(1, blur+spread), .5],
                         bounds=([.25, 0], [max(60, pad*2), 1]))
    radius, opacity = round(float(best.x[0])*4)/4, round(float(best.x[1]), 2)
    error = float(np.sqrt(np.mean((model(radius, opacity)[test]-target[test])**2))) if test.any() else None
    return dict(radius_px=radius, opacity=opacity, heldout_alpha_rmse=error)


def fit_svg_glows(isolated, render_svg):
    filters = {e.get('id'): e for e in isolated.iter() if e.tag == '{'+SVG+'}filter'}
    result = {}
    for identity, effect in filters.items():
        gaussian = effect.find('{'+SVG+'}feGaussianBlur')
        flood = effect.find('{'+SVG+'}feFlood')
        offset = effect.find('{'+SVG+'}feOffset')
        if gaussian is None or flood is None or offset is None:
            continue
        spread = effect.find('{'+SVG+'}feMorphology')
        shadow = dict(color=flood.get('flood-color'), opacity=float(flood.get('flood-opacity', 1)),
                      blur_px=2*float(gaussian.get('stdDeviation', 0)),
                      spread_px=float(spread.get('radius', 0)) if spread is not None else 0,
                      offset_x_px=float(offset.get('dx', 0)), offset_y_px=float(offset.get('dy', 0)))
        if shadow['offset_x_px'] or shadow['offset_y_px']:
            continue
        mask_root = copy.deepcopy(isolated)
        target = 'url(#'+identity+')'

        # 只保留该阴影的源字形及祖先变换；保留 defs，供渐变/遮罩引用。
        def retain(element):
            if element.get('filter') == target:
                del element.attrib['filter']
                return True
            found = False
            for child in list(element):
                if child.tag == '{'+SVG+'}defs':
                    continue
                if retain(child):
                    found = True
                else:
                    element.remove(child)
            return found

        if not retain(mask_root):
            continue
        raw = np.asarray(Image.open(io.BytesIO(render_svg(mask_root))).convert('RGBA'))[:, :, 3]/255
        fit = fit_alpha(raw, shadow['blur_px'], shadow['spread_px'])
        fit['opacity'] = round(fit['opacity']*shadow['opacity'], 6)
        result[shadow_key(shadow)] = fit
    return result
