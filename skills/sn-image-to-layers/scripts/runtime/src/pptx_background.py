"""把参数背景导出为底层形状组，每种填充独立编辑。"""
import copy
import math

import pathops

if __package__:
    from .pptx_export import IDENTITY, NS, emu, node, path_xml, transform
    from .pptx_graphics import (NativePathPen, inverse, linear_fill, solid_regions, stroke_path, path_for,
                                rectangle, rgba_for, stops_for)
else:
    from pptx_export import IDENTITY, NS, emu, node, path_xml, transform
    from pptx_graphics import (NativePathPen, inverse, linear_fill, solid_regions, stroke_path, path_for,
                               rectangle, rgba_for, stops_for)


def solid_fill(rgba):
    fill=node('a:solidFill')
    clr=node('a:srgbClr',fill,val=''.join(f'{round(v):02X}' for v in rgba[:3]))
    if rgba[3]<1:
        node('a:alpha',clr,val=round(rgba[3]*100000))
    return fill


def editable_shape(slide, group, name, region, fill):
    x,y,r,b=region.bounds
    width,height=r-x,b-y
    if width<=0 or height<=0:
        return
    shape=node('p:sp',group)
    slide.identity(shape,name)
    props=node('p:spPr',shape)
    slide.xfrm(props,x,y,width,height)
    geom=node('a:custGeom',props)
    for tag in ('avLst','gdLst','ahLst','cxnLst'):
        node('a:'+tag,geom)
    node('a:rect',geom,l=0,t=0,r='r',b='b')
    pen=NativePathPen()
    region.convertConicsToQuads(.01)
    region.draw(pen)
    path_xml(node('a:pathLst',geom),pen.recording.value,(1,0,0,1,-x,-y),width,height)
    props.append(fill)
    node('a:noFill',node('a:ln',props))


def radial_shape(slide, group, name, region, paint, stops):
    cx,cy=paint['center']
    rx,ry=paint['radii']
    mapping=transform(f"translate({cx} {cy}) rotate({paint.get('rotation_deg',0)}) scale({rx} {ry})")
    local=region.transform(*inverse(mapping))
    left,top,right,bottom=local.bounds
    radius=2*math.hypot(max(abs(left),abs(right)),max(abs(top),abs(bottom)))
    # 每个扇区使用可编辑的线性渐变；渐变坐标先在单位圆求出，再映射到原图。
    count=64
    for i in range(count):
        a,b=math.tau*i/count,math.tau*(i+1)/count
        mid=(a+b)/2
        wedge=pathops.Path()
        wedge.moveTo(0,0)
        wedge.lineTo(radius*math.cos(a),radius*math.sin(a))
        wedge.lineTo(radius*math.cos(b),radius*math.sin(b))
        wedge.close()
        part=pathops.op(region,wedge.transform(*mapping),pathops.PathOp.INTERSECTION)
        if list(part.verbs):
            end=math.cos(mid)*math.cos((b-a)/2),math.sin(mid)*math.cos((b-a)/2)
            fill=linear_fill(stops,(0,0),end,mapping,part.bounds)
            editable_shape(slide,group,name,part,fill)


def pattern_shapes(slide,group,name,region,pattern,paint,opacity):
    w,h=paint['size']
    ox,oy=paint['origin']
    mapping=transform(f"translate({ox} {oy}) rotate({paint.get('rotation_deg',0)})")
    local=region.transform(*inverse(mapping))
    left,top,right,bottom=local.bounds
    cols=range(math.floor(left/w),math.ceil(right/w))
    rows=range(math.floor(top/h),math.ceil(bottom/h))
    cell=rectangle(0,0,w,h)
    marks=[]
    for el,mark in zip(pattern,paint['marks'],strict=True):
        motif=path_for(el,{},(w,h))
        if mark['type']=='line':
            motif=stroke_path(motif,{'stroke-width':str(mark['width'])},(w,h),IDENTITY)
        clipped=pathops.op(motif,cell,pathops.PathOp.INTERSECTION)
        if list(clipped.verbs):
            marks.append((clipped,(*rgba_for(mark['color'])[:3],mark.get('opacity',1))))
    if opacity<1 and len(marks)>1:
        marks=solid_regions(marks,cell,limit=1024)
    for motif,rgba in marks:
        fill=solid_fill((*rgba[:3],rgba[3]*opacity))
        compound=pathops.Path()
        parts=0
        for row in rows:
            for col in cols:
                stamp=motif.transform(1,0,0,1,col*w,row*h)
                clipped=pathops.op(stamp,local,pathops.PathOp.INTERSECTION)
                if not list(clipped.verbs):
                    continue
                compound.addPath(clipped)
                parts+=1
                if parts==512:
                    editable_shape(slide,group,name,compound.transform(*mapping),copy.deepcopy(fill))
                    compound,parts=pathops.Path(),0
        if parts:
            editable_shape(slide,group,name,compound.transform(*mapping),fill)
    return 'native_compound_path'


def component_group(slide,parent,name,size):
    group=node('p:grpSp',parent)
    slide.identity(group,name,'grpSp')
    props=node('p:grpSpPr',group)
    tr=slide.xfrm(props,0,0,*size)
    node('a:chOff',tr,x=0,y=0)
    node('a:chExt',tr,cx=emu(size[0]),cy=emu(size[1]))
    return group


def slide_fill(slide,root,spec,size):
    if spec['type']=='solid' or (spec['type']=='layered' and not spec['layers']):
        fill=solid_fill((*rgba_for(spec.get('color') or spec['base_color'])[:3],1))
    elif spec['type']=='linear_gradient':
        gradient=root.find('{*}defs/{*}linearGradient')
        fill=linear_fill(stops_for(gradient,1),spec['start'],spec['end'],IDENTITY,(0,0,*size))
    else:
        return False
    bg=node('p:bg')
    node('p:bgPr',bg).append(fill)
    slide.root.find('p:cSld',NS).insert(0,bg)
    return True


def build_background(slide, group, layer, root, spec):
    size = (layer['crop']['width'], layer['crop']['height'])
    page = rectangle(0,0,*size)
    definitions = {el.get('id'):el for el in root.find('{*}defs')}
    elements = list(root)[1:]
    paints = ([{'paint':{'type':'solid','color':spec['base_color']}},*spec['layers']]
              if spec['type']=='layered' else [{'paint':spec}])
    parts = []
    for index, (element, entry) in enumerate(zip(elements, paints, strict=True)):
        paint = entry['paint']
        kind = paint['type']
        name = f"{layer['boxId']} / {index+1} {kind}"
        opacity = entry.get('opacity',1)
        region = pathops.op(path_for(element, {}, size), page, pathops.PathOp.INTERSECTION)
        if not list(region.verbs):
            continue
        form='native'
        if kind=='solid':
            editable_shape(slide,group,name,region,solid_fill((*rgba_for(paint['color'])[:3],opacity)))
        else:
            definition=definitions[element.get('fill')[5:-1]]
            if kind=='pattern':
                form=pattern_shapes(slide,component_group(slide,group,name,size),name,region,definition,paint,opacity)
            elif kind=='linear_gradient':
                fill=linear_fill(stops_for(definition,opacity),paint['start'],paint['end'],IDENTITY,region.bounds)
                editable_shape(slide,group,name,region,fill)
            elif kind=='radial_gradient':
                radial_shape(slide,component_group(slide,group,name,size),name,region,paint,stops_for(definition,opacity))
                form='native_gradient_sectors'
            else:
                raise ValueError('Unknown background paint '+str(kind))
        parts.append({'paint':kind,'fill':form,'name':name})
    return parts
