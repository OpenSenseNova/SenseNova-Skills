"""可信前景原位保留，仅用带掩膜的大块供体填充未知区域。"""
import hashlib
import io
from pathlib import Path
import numpy as np
from PIL import Image, ImageColor
from scipy.ndimage import binary_erosion, binary_fill_holes, distance_transform_edt, gaussian_filter, label, find_objects
from .contract import ALGORITHM, VERSION, MAX_PIXELS, MAX_SIDE, valid_box


def encode_png(image):
    output = io.BytesIO();image.save(output, format='PNG', compress_level=9)
    return output.getvalue()


def decode_mask(data, size):
    if len(data) > MAX_PIXELS*5:
        raise ValueError('掩膜文件过大')
    with Image.open(io.BytesIO(data)) as image:
        if image.format != 'PNG' or image.size != tuple(size) or getattr(image, 'is_animated', False):
            raise ValueError('掩膜必须是与取样区域同尺寸的 PNG')
        rgba = np.asarray(image.convert('RGBA'))
    if not ((rgba[:,:,3] == 255).all() and (rgba[:,:,0] == rgba[:,:,1]).all() and (rgba[:,:,0] == rgba[:,:,2]).all() and np.isin(rgba[:,:,0], [0,255]).all()):
        raise ValueError('掩膜必须为不透明黑白图：白色保留，黑色排除')
    return rgba[:,:,0] == 255


def read_crop(source, box):
    if not valid_box(box):
        raise ValueError('取样区域每边需 16–2048 px，总面积不超过 524288 像素')
    x, y, w, h = box
    with Image.open(source) as image:
        if x+w > image.width or y+h > image.height:
            raise ValueError('取样区域超出原图')
        return np.array(image.crop((x, y, x+w, y+h)).convert('RGB'))


def propose_mask(source, box, foreground=None, inset=2):
    if type(inset) is not int or not 0 <= inset <= 4:
        raise ValueError('边缘去污染范围应为 0–4 px')
    a = read_crop(source, box).astype(float)
    border = np.concatenate([a[0], a[-1], a[:,0], a[:,-1]])
    background = np.median(border, axis=0)
    distance = np.sqrt(((a-background)**2).sum(axis=2))
    threshold = min(64., max(24., float(np.percentile(np.linalg.norm(border-background, axis=1), 75))+8))
    mask = distance > threshold
    if foreground is not None:
        try:
            hint = np.array(ImageColor.getrgb(foreground), dtype=float)
        except (ValueError, TypeError) as error:
            raise ValueError('前景提示色需为有效 RGB 色值') from error
        if hint.shape != (3,):
            raise ValueError('前景提示色需为 RGB')
        # 内部取样框的边缘也是材质；有提示色时直接找目标色，不能先减去框边缘。
        mask = np.linalg.norm(a-hint, axis=2) <= 90
        # 保留目标色包围的小颗粒，较大异色内容和连通外部的背景仍排除。
        holes, _ = label(binary_fill_holes(mask) & ~mask)
        sizes = np.bincount(holes.ravel())
        for index, bounds in enumerate(find_objects(holes), 1):
            if bounds and sizes[index] <= 64 and all(s.stop-s.start <= 12 for s in bounds):
                mask[bounds] |= holes[bounds] == index
    components, _ = label(mask);counts = np.bincount(components.ravel())
    mask &= counts[components] >= 4
    if inset:
        mask = binary_erosion(mask, iterations=inset, border_value=1 if foreground is not None else 0)
    return encode_png(Image.fromarray(mask.astype('uint8')*255)), dict(known_pixels=int(mask.sum()), total_pixels=mask.size, inset=inset,
        strategy='foreground_hint' if foreground is not None else 'border_background')


def complete(a, mask, seed=20261113, donor_size=96):
    if type(seed) is not int or not 0 <= seed <= 2**32-1 or type(donor_size) is not int or not 16 <= donor_size <= 128:
        raise ValueError('随机种子或供体尺寸无效')
    h, w = mask.shape;side = min(donor_size,h,w)
    if not mask.any():
        raise ValueError('掩膜中没有保留区域，请自动识别或用保留笔刷标出材质')
    if mask.all():
        return a.copy(), dict(known_pixels=mask.size, total_pixels=mask.size, copied_patches=0, donor_size=side)
    f = a.astype(np.float32);rng = np.random.default_rng(seed+side)
    weight = gaussian_filter(mask.astype(float),24)
    field = np.stack([gaussian_filter(f[:,:,i]*mask,24)/np.maximum(weight,1e-5) for i in range(3)],axis=2)
    low = weight < .005
    if low.all():
        raise ValueError('可信前景过少，请缩小取样框或增加保留区域')
    indices = distance_transform_edt(low,return_distances=False,return_indices=True)
    field[low] = field[tuple(indices[:,low])]
    origins, means = [], []
    for y in sorted(set([*range(0,h-side+1,4),h-side])):
        for x in sorted(set([*range(0,w-side+1,4),w-side])):
            m = mask[y:y+side,x:x+side]
            if m.sum() < max(8,side*side*.08):
                continue
            origins.append((y,x));means.append(f[y:y+side,x:x+side][m].mean(axis=0))
    if not origins:
        raise ValueError('没有足够的带掩膜供体，请缩小范围或检查前景掩膜')
    origins = np.array(origins);means = np.array(means)
    out = np.zeros_like(a);out[mask] = a[mask];known = mask.copy();placements = 0

    def fill(y,x,anchor=None):
        nonlocal placements
        dest_known = known[y:y+side,x:x+side];unknown = ~dest_known
        if not unknown.any():
            return False
        target = out[y:y+side,x:x+side].astype(np.float32)
        center = field[y:y+side,x:x+side][unknown].mean(axis=0)
        distances = ((means-center)**2).mean(axis=1)
        pool = np.argsort(distances, kind='stable')[:min(650,len(origins))]
        if anchor is not None:
            ay,ax = anchor
            pool = pool[mask[origins[pool,0]+ay,origins[pool,1]+ax]]
            if not len(pool):
                pool = np.flatnonzero(mask[origins[:,0]+ay,origins[:,1]+ax])
        if not len(pool):
            return False
        pool = rng.choice(pool,min(80,len(pool)),replace=False);best = None
        for index in pool:
            sy,sx = origins[index];m = mask[sy:sy+side,sx:sx+side];new = m & unknown;count = int(new.sum())
            if not count:
                continue
            old = m & dest_known;patch = f[sy:sy+side,sx:sx+side]
            error = float(((patch[old]-target[old])**2).mean()) if old.any() else 400.
            score = error + float(distances[index])*.35 - 450*count/max(1,int(unknown.sum()))
            if best is None or score < best[0]:
                best = (score,index,new)
        if best is None:
            return False
        _,index,new = best;sy,sx = origins[index]
        out[y:y+side,x:x+side][new] = a[sy:sy+side,sx:sx+side][new]
        dest_known[new] = True;placements += 1
        return True

    step = side//2
    grid = [(y,x) for y in sorted(set([*range(0,h-side+1,step),h-side])) for x in sorted(set([*range(0,w-side+1,step),w-side]))]
    for _ in range(5):
        rng.shuffle(grid)
        for y,x in grid:
            fill(y,x)
        if known.all():
            break
    shifted = 0
    for _ in range(2000):
        if known.all():
            break
        uy,ux = np.where(~known);i = int(rng.integers(len(uy)));cy,cx = int(uy[i]),int(ux[i])
        y = max(0,min(h-side,cy-side//2));x = max(0,min(w-side,cx-side//2))
        if not fill(y,x,(cy-y,cx-x)):
            # 固定窗口的相同偏移可能没有供体；平移真实带掩膜块，使可信像素对齐空缺。
            sy, sx = np.where(mask)
            candidates = rng.choice(len(sy), min(650, len(sy)), replace=False)
            best = candidates[np.argmin(((f[sy[candidates],sx[candidates]]-field[cy,cx])**2).mean(axis=1))]
            dy, dx = cy-int(sy[best]), cx-int(sx[best])
            y0=max(0,int(sy[best])-side//2,-dy);y1=min(h,int(sy[best])+side//2+1,h-dy)
            x0=max(0,int(sx[best])-side//2,-dx);x1=min(w,int(sx[best])+side//2+1,w-dx)
            target = np.s_[y0+dy:y1+dy,x0+dx:x1+dx]; donor = np.s_[y0:y1,x0:x1]
            new = mask[donor] & ~known[target]
            out[target][new] = a[donor][new];known[target][new] = True
            placements += 1;shifted += 1
    if not known.all():
        raise ValueError('纹理补全未收敛，请缩小取样范围或增加可信前景')
    return out, dict(known_pixels=int(mask.sum()), total_pixels=mask.size, copied_patches=placements, shifted_patches=shifted, donor_size=side)


def sample_source(source, source_box, mask_png, seed=20261113, donor_size=96):
    a = read_crop(source, source_box);mask = decode_mask(mask_png, source_box[2:])
    result, stats = complete(a,mask,seed,donor_size)
    png = encode_png(Image.fromarray(result));canonical_mask = encode_png(Image.fromarray(mask.astype('uint8')*255))
    digest = lambda data: hashlib.sha256(data).hexdigest()
    record = dict(version=VERSION,algorithm=ALGORITHM,source_sha256=digest(Path(source).read_bytes()),source_box=list(source_box),
                  mask_sha256=digest(canonical_mask),asset_sha256=digest(png),width=source_box[2],height=source_box[3],
                  seed=seed,donor_size=stats['donor_size'],mapping=dict(space='page',origin=source_box[:2],scale=[1,1],repeat='tile'))
    return dict(texture=record,png=png,mask_png=canonical_mask,stats=stats)
