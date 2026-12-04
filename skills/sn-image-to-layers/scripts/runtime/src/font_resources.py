"""项目字体、桌面字面与在线字体的按需获取和显式文件渲染。"""
from png_artifact import save_png
from runtime_metadata import timed
from contextlib import nullcontext
import hashlib
import copy
import io
import json
import math
import os
import re
import struct
import unicodedata
from functools import lru_cache
from pathlib import Path

from fontTools.ttLib import TTFont, TTLibError
from PIL import Image, ImageChops, ImageDraw, features as pillow_features
from font_coverage import SELECTOR, TEXT_UNITS, font_coverage, missing_characters, text_face
from font_cache import project_files, publish_font
from font_embedding_rights import embedding_error
from text_layout import paragraph_groups, calibrate_positions, measure_ink_boxes, foreground_mask, height_tolerance
import text_effects


class FontFailure(ValueError):
    def __init__(self, reason, **details):
        super().__init__(reason)
        self.details = details


def normalized(value):
    return ''.join(c for c in value.casefold() if c.isalnum())


OPTICAL_VARIANTS = ('display', 'caption', 'subhead', 'poster', 'titling')
WIDTH_VARIANTS = {'ultracondensed': 1, 'extracondensed': 2, 'semicondensed': 4, 'condensed': 3,
                  'narrow': 3, 'semiexpanded': 6, 'extraexpanded': 8, 'ultraexpanded': 9,
                  'expanded': 7, 'extended': 7, 'wide': 7}
STYLE_SUFFIXES = sorted((*OPTICAL_VARIANTS, *WIDTH_VARIANTS, 'extralight', 'ultralight', 'semibold',
                         'demibold', 'extrabold', 'ultrabold', 'regular', 'italic', 'oblique',
                         'medium', 'light', 'thin', 'bold', 'black', 'heavy'), key=len, reverse=True)


def family_parts(value):
    base, variants = normalized(value), []
    while True:
        suffix = next((s for s in STYLE_SUFFIXES if base.endswith(s) and len(base) > len(s) + 2), None)
        if suffix is None:
            return base, variants
        variants.append(suffix)
        base = base[:-len(suffix)]


def font_alternative(info, family, weight, style):
    base, requested_parts = family_parts(family)
    if base not in {family_parts(name)[0] for name in info['names']} or matches(info, family, weight, style):
        return None
    weights = info['axes'].get('wght', [info['weight']] * 3)
    actual_weight = max(weights[0], min(weight, weights[2]))
    actual_style = 'italic' if info['italic'] else 'normal'
    variants = info.get('optical_variants', [])
    requested_variants = sorted(set(requested_parts) & set(OPTICAL_VARIANTS))
    width = info.get('width_class', 5)
    width_variants = info.get('width_variants', [])
    requested_width_variants = sorted(set(requested_parts) & set(WIDTH_VARIANTS))
    requested_width = next((WIDTH_VARIANTS[p] for p in requested_parts if p in WIDTH_VARIANTS), 5)
    changes = {key: {'requested': requested, 'actual': actual} for key, requested, actual in (
        ('weight', weight, actual_weight), ('style', style, actual_style),
        ('width_class', requested_width, width), ('width_variants', requested_width_variants, width_variants),
        ('optical_variants', requested_variants, variants)) if requested != actual}
    return {'font_family': info['family'], 'font_weight': actual_weight, 'font_style': actual_style,
            'font_width_class': width, 'font_width_variants': width_variants, 'font_optical_variants': variants, 'changes': changes,
            'score': [int(style != actual_style), int(requested_variants != variants),
                      max(abs(requested_width - width), int(requested_width_variants != width_variants)), abs(weight - actual_weight)]}


def nearby_fonts(resources, family, weight, style, content='', limit=2):
    ranked, seen = [], set()
    for info in resources:
        candidate = font_alternative(info, family, weight, style)
        if candidate is None or missing_characters(info, content):
            continue
        identity = info.get('sha256', info.get('file'))
        if identity is not None and identity in seen:
            continue
        seen.add(identity)
        ranked.append({**candidate, 'resource': info})
    ranked.sort(key=lambda c: (c['score'], c['font_weight'], c['resource'].get('file', '')))
    if len(ranked) > 1:
        first = ranked[0]
        opposite = next((c for c in ranked[1:] if c['score'][:3] == first['score'][:3]
                         and (c['font_weight'] - weight) * (first['font_weight'] - weight) < 0), None)
        if opposite is not None:
            ranked.remove(opposite)
            ranked.insert(1, opposite)
    return ranked[:limit]


def license_metadata(font):
    def names(number):
        return '\n'.join(dict.fromkeys(n.toUnicode() for n in font['name'].names if n.nameID == number))
    return {'font_version': names(5), 'copyright': names(0), 'declaration': names(13),
            'declared_urls': names(14), 'fs_type': font['OS/2'].fsType}


def font_info(file):
    with (nullcontext(file) if isinstance(file, TTFont) else TTFont(file, lazy=True)) as font:
        names = sorted({n.toUnicode() for n in font['name'].names if n.nameID in (1, 16)})
        subfamilies = sorted({n.toUnicode() for n in font['name'].names if n.nameID in (2, 17)})
        # 同一排印家族中的明确光学款式不能因共享ID16而替代普通款式。
        parts = {p for name in names for p in family_parts(name)[1]}
        parts.update(p for name in subfamilies for p in (family_parts(name)[0], *family_parts(name)[1]))
        variants = parts & set(OPTICAL_VARIANTS)
        width_variants = parts & set(WIDTH_VARIANTS)
        width = font['OS/2'].usWidthClass
        office_names = {n.toUnicode() for n in font['name'].names if n.nameID == 1}
        matching_names = [name for name in names if variants <= set(family_parts(name)[1])
                          and width_variants <= set(family_parts(name)[1])
                          and (width == 5 or width_variants or name in office_names)]
        axes = {a.axisTag: [a.minValue, a.defaultValue, a.maxValue]
                for a in font['fvar'].axes} if 'fvar' in font else {}
        return {'family': font['name'].getBestFamilyName(), 'names': names,
                'subfamilies': subfamilies, 'matching_names': matching_names, 'editable_embedding': embedding_error(font) is None,
                'weight': font['OS/2'].usWeightClass, 'italic': bool(font['OS/2'].fsSelection & (1 | 512)),
                'monospace': bool(font['post'].isFixedPitch), 'width_class': width, 'width_variants': sorted(width_variants), 'optical_variants': sorted(variants),
                'axes': axes, **font_coverage(font),
                'license': {**license_metadata(font), 'status': 'unverified', 'cause': 'license_missing',
                            'kind': None, 'source': 'font_metadata', 'url': None}}


def matches(info, family, weight, style):
    weights = info['axes'].get('wght', [info['weight']] * 3)
    return (normalized(family) in {normalized(n) for n in info.get('matching_names', info['names'])}
            and weights[0] <= weight <= weights[2]
            and info['italic'] == (style == 'italic'))


def require_coverage(info, content):
    missing = missing_characters(info, content)
    if missing:
        raise FontFailure('missing_glyphs', family=info['family'], characters=missing,
                          codepoints=[f'U+{ord(c):04X}' for c in missing])


def local_license(file, info, digest, directory=None):
    directory = directory or file.parent
    evidence = {**info['license'], 'font_sha256': digest}
    provenance = {'url': None, 'sha256': digest}
    sidecar = directory / 'source.json'
    if sidecar.is_file():
        raw = sidecar.read_text()
        try:
            saved = json.loads(raw)
        except json.JSONDecodeError:
            saved = {}
            evidence.update(cause='invalid_license_provenance', original_provenance=raw)
        if saved.get('sha256') == digest and 'license' not in saved:
            provenance = saved
        if saved.get('sha256') == digest and isinstance(saved.get('license'), dict) and saved['license'].get('font_sha256') == digest:
            provenance = saved
            evidence = {**evidence, **saved['license']}
            # 旧缓存没有显式状态，保留证据但不替它补写“许可已通过”。
            if 'status' not in saved['license']:
                evidence.update(status='unverified', cause='legacy_license_unverified')
    if evidence['status'] == 'verified':
        evidence.pop('cause', None)
    license_name = provenance.get('license_filename')
    if license_name and not (directory / license_name).is_file():
        evidence.update(status='unverified', cause='license_file_missing')
        license_name = None
    if not license_name:
        license_name = next((name for name in ('LICENSE.txt', 'OFL.txt', 'UFL.txt', 'COPYING') if (directory / name).is_file()), None)
    if 'license' not in provenance and evidence.get('cause') == 'license_missing' and (license_name or evidence['declaration']):
        evidence['cause'] = 'local_license_unverified'
    if not license_name and evidence['status'] == 'verified':
        evidence.update(status='unverified', cause='license_file_missing')
    provenance = {**provenance, 'license': evidence, 'license_filename': license_name}
    return {**info, 'license': evidence, 'provenance': provenance,
            'license_filename': license_name}


def project_info(file, source, member, info, digest):
    result = local_license(file, info, digest, source.parent)
    if member is not None:
        result['provenance'].update(provider='local', url=source.resolve().as_uri() + f'#{member}')
        if result['license_filename']:
            result['license_file'] = str(source.parent / result['license_filename'])
    return result


def implicit_width(info):
    return info.get('width_class', 5) != 5 and not bool(info.get('width_variants'))


def local_font(root, family, weight, style, content='', editable_only=False, cache=None):
    fallback = None
    for directory in ('common', 'downloaded'):
        for file, source, member in project_files(root, directory, cache):
            info = font_info(file)
            if (not editable_only or info['editable_embedding']) and matches(info, family, weight, style) and not missing_characters(info, content):
                match = (file, source, member, info)
                if not implicit_width(info):
                    return file, project_info(*match, hashlib.sha256(file.read_bytes()).hexdigest())
                fallback = fallback or match
    if fallback:
        file = fallback[0]
        return file, project_info(*fallback, hashlib.sha256(file.read_bytes()).hexdigest())


def font_index(root, cache=None):
    resources = {}
    for directory in ('common', 'downloaded'):
        for file, source, member in project_files(root, directory, cache):
            digest = hashlib.sha256(file.read_bytes()).hexdigest()
            if digest not in resources:
                try:
                    info = font_info(file)
                except TTLibError:
                    continue
                resources[digest] = {**project_info(file, source, member, info, digest), 'file': str(file.resolve()), 'sha256': digest, 'source': 'local'}
    return sorted(resources.values(), key=implicit_width)


def spdx_license(text):
    match = re.search(r'(?im)^\s*SPDX-License-Identifier:\s*(OFL-1\.1|Apache-2\.0)[ \t]*$', text)
    return {'ofl-1.1': 'OFL-1.1', 'apache-2.0': 'Apache-2.0'}[match[1].lower()] if match else None


def license_kind(data, complete=True):
    if not complete and (identifier := spdx_license(data.decode('utf-8', errors='replace'))):
        return identifier
    text = ' '.join(data.decode('utf-8', errors='replace').lower().split())
    if ('sil open font license' in text and 'version 1.1' in text
            and (not complete or 'permission is hereby granted' in text)):
        return 'OFL-1.1'
    if ('apache license' in text and 'version 2.0' in text
            and (not complete or 'grant of copyright license' in text)):
        return 'Apache-2.0'
    if all(part in text for part in (
            'bitstream vera fonts copyright', 'dejavu changes are in public domain',
            'permission is hereby granted', 'the above copyright and trademark notices',
            'no copy of one or more of the font software typefaces may be sold by itself')):
        return 'Bitstream-Vera/Arev'
    return None


def embedded_license(content, face_declaration, trace):
    with TTFont(io.BytesIO(content), lazy=True) as font:
        metadata = license_metadata(font)
    declaration = metadata['declaration']
    expected = license_kind(declaration.encode(), complete=False)
    supplied = face_declaration if license_kind(face_declaration) else b''
    actual = license_kind(supplied) if supplied else None
    details = {}
    if any(part in declaration.lower() for part in (
            'permitted by the eula', 'you may not copy or distribute', 'personal use only')):
        details['cause'] = 'restricted_license'
    elif declaration and not expected:
        details['cause'] = 'unsupported_license_declaration'
    elif not actual:
        details['cause'] = 'license_missing'
    elif expected and actual != expected:
        details = {'cause': 'license_conflict', 'declared_license': expected, 'supplied_license': actual}
    evidence = {**metadata, 'font_sha256': hashlib.sha256(content).hexdigest(),
                'status': 'unverified' if details else 'verified', 'kind': actual,
                'source': 'font_metadata', 'url': None, **details}
    if trace is not None:
        trace.append({'stage': 'license', **evidence})
    notice = '\n\n'.join(x for x in (metadata['copyright'], declaration, metadata['declared_urls']) if x)
    return ((notice + '\n\n').encode() + supplied if notice and supplied else supplied), evidence


def resolve_font(root, family, weight, style, trace=None, content='', system_faces=None, system_cache=None):
    editable_only = system_faces is not None
    local = local_font(root, family, weight, style, content, editable_only, system_cache)
    if local:
        file, info = local
        return {**info, 'file': str(file.resolve()), 'sha256': hashlib.sha256(file.read_bytes()).hexdigest(), 'source': 'local'}
    if system_faces:
        from system_fonts import resolve_system
        system = resolve_system(system_faces, system_cache or root/'.system-fonts', family, weight, style, content, trace)
        if system:
            return system
    partial_font = local_font(root, family, weight, style, editable_only=editable_only, cache=system_cache)
    if partial_font:
        require_coverage(partial_font[1], content)
    available = nearby_fonts(font_index(root, system_cache), family, weight, style)
    raise FontFailure('font_not_found', **({'available_font_candidates': available} if available else {}))


def cache_font(root, family, result, source):
    filename, data, info, license_data, url = result
    digest = hashlib.sha256(data).hexdigest()
    license_name = info.get('license_filename', 'LICENSE.txt') if license_data else None
    provenance = {'url': url, 'sha256': digest, 'provider': source, 'license_filename': license_name,
                  **({'license': info['license']} if info.get('license') else {})}
    file, provenance = publish_font(root, filename, data, provenance,
                                    {license_name: license_data} if license_name else {}, font_info)
    evidence = file.parent / provenance.get('evidence_directory', '')
    result = local_license(file, info, digest, evidence)
    if result['license_filename']:
        result['license_file'] = str(evidence / result['license_filename'])
    return {**info, **result, 'file': str(file.resolve()), 'sha256': digest, 'source': provenance['provider']}


def _layout_parameters(text, fonts):
    # 失败反馈只保留可解释的有效参数，不携带字体文件内容和完整字库覆盖表。
    line_keys = ('text', 'paragraph_id', 'bbox', 'ink_bbox', 'ink_bbox_source', 'baseline_y',
                 'normalize_candidate_size', 'candidate_size_adjustment', 'layout_adjustment',
                 'joint_tracking_delta_px', 'joint_tracking_rejected', 'rotation_deg', 'skew_x_deg')
    style_keys = ('start', 'end', 'font_family', 'font_weight', 'font_style', 'font_size_px',
                  'requested_font_size_px', 'letter_spacing_px', 'baseline_shift_px')
    return [{**{key: copy.deepcopy(line[key]) for key in line_keys if key in line},
             'styles': [{**{key: span[key] for key in style_keys if key in span},
                         'resolved_font_family': fonts[span['font_key']]['family']}
                        for span in line.get('style_runs') or [line]]}
            for line in text['lines']]


def render_text(text, fonts, width, height, output, source=None):
    from text_geometry import normalize_candidate_sizes, fit_joint_tracking
    if (source and int(os.environ.get('TEXT_LAYOUT_MAX_REPAIRS', '3')) > 0
            and any(s.get('font_size_inherited') for l in text['lines'] for s in l.get('style_runs', []))):
        from text_inline import fit_inherited_sizes
        text = fit_inherited_sizes(text, fonts, source)

    def prepare(value):
        value = normalize_candidate_sizes(value, fonts) if any(l.get('normalize_candidate_size') for l in value['lines']) else value
        return fit_joint_tracking(value, fonts) if any(l.get('joint_size_tracking') for l in value['lines']) else value

    geometric = any(line.get('rotation_deg') or line.get('skew_x_deg') or line.get('writing_mode', 'horizontal-tb') != 'horizontal-tb' for line in text['lines'])
    def render_prepared(value, prepared):
        if not geometric:
            return _render_fitted_text(prepared, fonts, width, height, output, source)
        from text_geometry import render_geometry
        try:
            return render_geometry(prepared, fonts, width, height, output)
        except FontFailure as error:
            if not source or str(error) not in ('layout_overflow', 'layout_underfill') or int(os.environ.get('TEXT_LAYOUT_MAX_REPAIRS', '3')) == 0:
                raise
            from text_inline import fit_inherited_sizes
            fitted = fit_inherited_sizes(value, fonts, source, include_explicit=True)
            if fitted == value:
                raise
            result = render_geometry(prepare(fitted), fonts, width, height, output)
            result['initial_layout_error'] = str(error)
            return result
    def fitted_render(value, stage):
        prepared = prepare(value)
        try:
            return render_prepared(value, prepared)
        except FontFailure as error:
            error.details['layout_context'] = {
                'stage': stage, 'requested': _layout_parameters(value, fonts),
                'prepared': _layout_parameters(prepared, fonts),
            }
            raise
    original_error = None
    try:
        original = fitted_render(text, 'initial')
    except FontFailure as error:
        if not source or str(error) not in ('layout_overflow', 'layout_underfill'):
            raise
        original_error = error
    if not source:
        return original
    original_image = None
    if original_error is None:
        with Image.open(output) as image:
            original_image = image.copy()
    # 首次排版失败也允许一次原图补测；先纠正边界，再按候选字高校正字号。
    measured_text = copy.deepcopy(text)
    with Image.open(source) as reference:
        if reference.size != (width, height):
            raise FontFailure('text_source_size_mismatch')
        geometry = measure_ink_boxes(measured_text['lines'], reference)
    if not any(l.get('ink_bbox_source') == 'source_pixels' for l in measured_text['lines']):
        if original_error is not None:
            original_error.details['source_geometry'] = geometry
            raise original_error
        original['source_geometry'] = geometry
        return original
    if original_error is not None:
        for line in measured_text['lines']:
            if line.get('ink_bbox_source') == 'source_pixels' and not any(s.get('group_font_size_locked') for s in line.get('style_runs') or [line]):
                line['normalize_candidate_size'] = True
                line['joint_size_tracking'] = True
    try:
        measured = fitted_render(measured_text, 'source_pixels')
        measured['source_geometry'] = geometry
    except FontFailure as error:
        if str(error) not in ('layout_overflow', 'layout_underfill'):
            raise
        if original_error is not None:
            error.details['initial_layout_error'] = str(original_error)
            error.details['initial_layout_context'] = original_error.details.get('layout_context')
            error.details['source_geometry'] = geometry
            raise
        save_png(original_image, output)
        original['geometry_fit'] = {'status': 'kept', 'reason': 'measured_'+str(error)}
        original['source_geometry'] = geometry
        return original
    with Image.open(source) as reference:
        target = foreground_mask(reference, text['lines'], (0, 0, width, height))
    def score(image):
        alpha = image.getchannel('A').point([255 if n >= 96 else 0 for n in range(256)])
        count = lambda value: value.histogram()[255]
        return 2 * count(ImageChops.darker(alpha, target)) / max(1, count(alpha) + count(target))
    with Image.open(output) as image:
        after = score(image)
    before = score(original_image) if original_image is not None else None
    if original_error is not None:
        measured['geometry_fit'] = {'status': 'adjusted', 'reason': 'initial_'+str(original_error),
                                   'score_before': None, 'score_after': round(after, 4)}
        return measured
    if after < before + .005:
        save_png(original_image, output)
        result = original
    else:
        result = measured
    result['geometry_fit'] = {'status': 'adjusted' if result is measured else 'kept', 'score_before': round(before, 4), 'score_after': round(after if result is measured else before, 4), 'candidate_score': round(after, 4)}
    result['source_geometry'] = geometry
    return result


@timed('text_layout_repair')
def _render_fitted_text(text, fonts, width, height, output, source=None):
    fitted = copy.deepcopy(text)
    groups = paragraph_groups(fitted['lines'])
    # 同段落统一调整字号；字高不足允许有限放大，保持各行及行内比例。
    repair_limit = int(os.environ.get('TEXT_LAYOUT_MAX_REPAIRS', '3'))
    if repair_limit < 0:
        raise FontFailure('invalid_layout_repair_limit')
    repairs = int(any(l.get('inline_size_adjustments') for l in fitted['lines']))
    for _ in range((repair_limit + 1) * (len(fitted['lines']) + 1)):
        try:
            image, rendered = _render_text_exact(fitted, fonts, width, height, groups)
            break
        except FontFailure as error:
            error.details['effective_layout'] = _layout_parameters(fitted, fonts)
            if str(error) == 'ink_tracking_fit':
                fitted['lines'][error.line_index]['style_runs'] = error.runs
                fitted['lines'][error.line_index]['tracking_fit'] = True
                continue
            if str(error) not in ('layout_overflow', 'layout_underfill') or not hasattr(error, 'line_index'):
                raise
            if repairs >= repair_limit:
                raise
            repairs += 1
            indices = next(group for group in groups if error.line_index in group)
            partial_content = any(fitted['lines'][i].get('content_status') == 'partial' for i in indices)
            growing = str(error) == 'layout_underfill'
            if partial_content and growing:
                raise
            current_scale = min((fitted['lines'][i].get('layout_adjustment') or {}).get('scale', 1) for i in indices)
            factor = min(error.fit_ratio, 1.15/current_scale) if growing else min(.99, error.fit_ratio * .995)
            if growing and (factor <= 1 or factor < error.details['minimum_scale']):
                error.details['repair_status'] = 'paragraph_height_conflict' if error.fit_ratio < error.details['minimum_scale'] else 'scale_limit'
                raise
            scale = current_scale * factor
            minimum_scale = .90 if partial_content else .85
            if scale < minimum_scale:
                raise
            failed = fitted['lines'][error.line_index]
            if ('ink_bbox' in failed and error.details.get('dimensions') == ['width']
                    and not partial_content
                    and error.details['actual_size'][1]*factor < failed['ink_bbox'][3]*.9-2):
                error.details['constraint'] = 'cross_axis_underfill'
                raise
            for index in indices:
                line, original = fitted['lines'][index], text['lines'][index]
                spans = line.get('style_runs') or [line]
                originals = original.get('style_runs') or [original]
                for span, requested in zip(spans, originals):
                    span['requested_font_size_px'] = requested['font_size_px']
                    span['letter_spacing_px'] = requested.get('letter_spacing_px', 0) * scale
                    span['baseline_shift_px'] = requested.get('baseline_shift_px', 0) * scale
                    span['font_size_px'] = requested['font_size_px'] * scale
                line.pop('tracking_fit', None)
                line['layout_adjustment'] = {'method': 'paragraph_font_size_fit', 'minimum_scale': minimum_scale, 'maximum_scale': 1 if partial_content else 1.15, 'scale': scale}
    else:
        raise FontFailure('layout_overflow')
    calibration = {'method': 'source_color_overlap', 'status': 'source_unavailable', 'paragraphs': []}
    if source:
        with Image.open(source) as reference:
            if reference.size != image.size:
                raise FontFailure('text_source_size_mismatch')
            image, records = calibrate_positions(image, rendered, groups, reference)
        calibration.update(status='evaluated', paragraphs=records)
    for line in rendered:
        line.pop('_image', None)
        line['layout_x'] = line['x']
    save_png(image, output)
    return {'content': text['content'], 'index_unit': 'unicode_codepoint', 'lines': rendered, 'inferred_ranges': text.get('inferred_ranges', []),
            'coordinate_system': 'crop_pixels', 'layout_version': 3, 'source_geometry': [], 'position_calibration': calibration,
            'layout_repairs': repairs, 'layout_repair_limit': repair_limit,
            'reconstruction_status': 'estimated', 'visual_validation': 'unverified', 'preview_status': 'current'}


def tracking_delta(line, extent, target, axis_gain=1):
    """横排与仿射文字共用有限字距拟合；只移动字形，过宽候选不靠挤字通过。"""
    spans = line.get('style_runs') or [line]
    difference = target-extent
    tolerance = min(2, max(.5, line['font_size_px']*.1))
    if (line.get('joint_tracking_rejected') or line.get('content_status') == 'partial' or 'ink_bbox' not in line
            or line.get('writing_mode', 'horizontal-tb') != 'horizontal-tb'
            or len(TEXT_UNITS.findall(line['text'])) < 2 or not all(_supports_tracking(c) for c in TEXT_UNITS.findall(line['text']))
            or abs(difference) <= tolerance or difference < -extent*.1 and not line.get('joint_size_tracking')):
        return None
    delta = difference/((len(TEXT_UNITS.findall(line['text']))-1)*axis_gain)
    return delta if abs(delta) <= min(s['font_size_px'] for s in spans)*.15 else None


def _ink_bounds(face, value, features=None):
    mask, offset = face.getmask2(value, anchor='ls', features=features)
    bounds = mask.getbbox()
    return tuple(bounds[i] + offset[i % 2] for i in range(4)) if bounds else None


def _supports_tracking(char):
    code = ord(char[0])
    category = unicodedata.category(char[0])
    # 标点按 Unicode 类别接收，避免区块白名单漏字；组合字符和连写控制符仍不能逐码点加距。
    return (category.startswith(('P', 'S')) or 0x2070 <= code <= 0x209f and category.startswith('N')
            or 0x2160 <= code <= 0x2188 and category == 'Nl'
            or code < 0x300 or 0x3000 <= code <= 0x303f
            or 0x3400 <= code <= 0x9fff or 0xff01 <= code <= 0xff60
            or 0xffe0 <= code <= 0xffee or 0x20000 <= code <= 0x323af)


@lru_cache(maxsize=32)
def _vertical_font_bytes(filename, digest, features=('vert', 'vrt2')):
    # 无 libraqm 时在内存中应用字体自身的竖排字形替换；磁盘和打包字体保持原文件。
    with TTFont(filename) as font:
        if 'GSUB' not in font or font['GSUB'].table.FeatureList is None:
            return Path(filename).read_bytes()
        table = font['GSUB'].table
        indices = [i for record in table.FeatureList.FeatureRecord if record.FeatureTag in features
                   for i in record.Feature.LookupListIndex]
        for index in dict.fromkeys(indices):
            lookup = table.LookupList.Lookup[index]
            for subtable in lookup.SubTable:
                subtable = getattr(subtable, 'ExtSubTable', subtable)
                mapping = getattr(subtable, 'mapping', {})
                for cmap in font['cmap'].tables:
                    if cmap.isUnicode():
                        cmap.cmap = {code: mapping.get(glyph, glyph) for code, glyph in cmap.cmap.items()}
        data = io.BytesIO()
        font.save(data)
        return data.getvalue()


def _vertical_features(span):
    features = span.get('vertical_features', ['vert', 'vrt2'])
    return features + (['-vrt2'] if 'vrt2' not in features else [])


def _render_text_exact(text, fonts, width, height, groups):
    image = Image.new('RGBA', (width, height))
    rendered, faces, layouts, line_advances = [], {}, [], []
    for line_index, line in enumerate(text['lines']):
        spans = line.get('style_runs') or [{**line, 'start': 0, 'end': len(line['text'])}]
        rich = len(spans) > 1 and not line.get('glyph_fallback_preserve_shaping', False)
        shaping = pillow_features.check_feature('raqm')
        if (not shaping or len(spans) > 1) and any(unicodedata.combining(c) or 0x590 <= ord(c) <= 0x1cff for s in spans if not s.get('emoji') for c in s['text']):
            raise FontFailure('unsupported_text_shaping')
        features = ['-kern', '-liga', '-clig'] if rich and shaping else None
        measurements, cursor, span_boxes, advances = [], 0, [], []
        ink_left = ink_top = float('inf')
        ink_right = ink_bottom = float('-inf')
        for span in spans:
            span_features = _vertical_features(span) if span.get('vertical_glyph') and shaping else features
            resource = fonts[span['font_key']]
            coverage = resource['coverage']
            if not span.get('emoji') and missing_characters(resource, span['text']):
                raise FontFailure('missing_glyphs')
            axes = {tag: span['font_weight'] if tag == 'wght' else values[1] for tag, values in resource['axes'].items()}
            spacing = span.get('letter_spacing_px', 0)
            if span.get('emoji'):
                from emoji_font import render_cluster
                face, box, advance, _ = render_cluster(Path(resource['file']).read_bytes(), span['text'], span['font_size_px'])
            else:
                vertical_face = span.get('vertical_glyph') and not shaping
                vertical_tags = tuple(span.get('vertical_features', ['vert', 'vrt2'])) if vertical_face else ()
                variant_text = span['text'] if not shaping and SELECTOR.search(span['text']) else None
                key = (resource['sha256'], span['font_size_px'], span['font_weight'], vertical_tags, variant_text)
                if key not in faces:
                    font_data = io.BytesIO(_vertical_font_bytes(resource['file'], resource['sha256'], vertical_tags)) if vertical_face else resource['file']
                    face = text_face(font_data, span['font_size_px'], span['text'])
                    if axes:
                        face.set_variation_by_axes(list(axes.values()))
                    faces[key] = face
                face = faces[key]
                chars = TEXT_UNITS.findall(span['text'])
                if spacing or span.get('word_spacing_px'):
                    if spacing and not all(_supports_tracking(c) for c in chars):
                        raise FontFailure('unsupported_letter_spacing')
                    boxes = []
                    advance = 0
                    for part, pen, width_px in text_effects.spaced_pieces(span,face,span_features):
                        advance = pen + width_px
                        bounds = _ink_bounds(face,part,None if spacing else span_features)
                        if bounds:
                            boxes.append((pen+bounds[0],bounds[1],pen+bounds[2],bounds[3]))
                    box = (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)) if boxes else None
                else:
                    box = _ink_bounds(face, span['text'], span_features)
                    advance = face.getlength(span['text'], features=span_features)
            if box:
                ink_left = min(ink_left, cursor + box[0])
                ink_right = max(ink_right, cursor + box[2])
            span_boxes.append(box)
            enriched = {**span, 'font_file': resource['packaged_file'], 'font_sha256': resource['sha256'],
                        'font_family': resource['family'], 'font_coverage': coverage, 'font_axes': axes,
                        'font_source': resource['source'], **({'glyph_ink_bbox': box} if span.get('emoji') else {}),
                        'requested_font_family': resource.get('requested_font_family', span.get('font_family', resource['family'])),
                        'font_substitution': resource.get('font_substitution')}
            measurements.append(({**enriched, 'x_offset': cursor}, face, cursor))
            advances.append(advance)
            cursor += advance + spacing
        cursor -= spans[-1].get('letter_spacing_px', 0)
        if ink_left == float('inf'):
            raise FontFailure('empty_text_render')
        # 以正常主体的墨迹为参照，先对齐大小字，再应用上标/下标偏移。
        visible = [i for i, box in enumerate(span_boxes) if box]
        anchors = [i for i in visible if spans[i].get('vertical_align', 'baseline') == 'baseline' and not spans[i].get('baseline_shift_px', 0)]
        anchor = max(anchors or visible, key=lambda i: spans[i]['font_size_px'])
        reference = span_boxes[anchor]
        for (span, _, _), box in zip(measurements, span_boxes):
            offset = 0
            if box:
                alignment = span.get('vertical_align', 'baseline')
                if alignment == 'top':
                    offset = reference[1] - box[1]
                elif alignment == 'bottom':
                    offset = reference[3] - box[3]
                elif alignment == 'middle':
                    offset = (reference[1] + reference[3] - box[1] - box[3]) / 2
            offset -= span.get('baseline_shift_px', 0)
            span['baseline_offset_px'] = offset
            if box:
                ink_top = min(ink_top, box[1] + offset)
                ink_bottom = max(ink_bottom, box[3] + offset)
        layouts.append((measurements, (ink_left, ink_top, ink_right, ink_bottom), features))
        line_advances.append(advances)
    for line_index, line in enumerate(text['lines']):
        measurements, (ink_left, ink_top, ink_right, ink_bottom), features = layouts[line_index]
        ink_width, ink_height = ink_right - ink_left, ink_bottom - ink_top
        if line.get('candidate_size_adjustment') and 'ink_bbox' in line and ink_height < line['ink_bbox'][3]-height_tolerance(line['ink_bbox'][3]):
            group = next(group for group in groups if line_index in group)
            upper = min((text['lines'][i]['ink_bbox'][3]+height_tolerance(text['lines'][i]['ink_bbox'][3])) / max(layouts[i][1][3]-layouts[i][1][1], 1)
                        for i in group if 'ink_bbox' in text['lines'][i])
            error = FontFailure('layout_underfill', line_index=line_index, dimensions=['height'],
                                constraint='candidate_height_preservation', actual_size=[ink_width, ink_height],
                                target_size=line['ink_bbox'][2:], minimum_scale=(line['ink_bbox'][3]-height_tolerance(line['ink_bbox'][3]))/max(ink_height, 1))
            error.line_index = line_index
            error.fit_ratio = min(line['ink_bbox'][3]/max(ink_height, 1), upper)
            raise error
        target_x, target_y, target_w, target_h = line['bbox']
        # 字形高度由字体度量控制，横向少量误差用真实字距消化，不拉伸字形。
        tracking_runs = line.get('style_runs') or [line]
        delta = tracking_delta(line, ink_width, line.get('ink_bbox', line['bbox'])[2])
        if delta is not None and not line.get('tracking_fit') and int(os.environ.get('TEXT_LAYOUT_MAX_REPAIRS', '3')) > 0:
            error = FontFailure('ink_tracking_fit')
            error.line_index = line_index
            error.runs = [{**span, 'letter_spacing_px': span.get('letter_spacing_px', 0)+delta} for span in tracking_runs]
            raise error
        def overflow(dimensions):
            error = FontFailure('layout_overflow', line_index=line_index, dimensions=dimensions,
                                actual_size=[ink_width, ink_height], target_size=[target_w, target_h],
                                canvas_size=[width, height])
            error.line_index = line_index
            anchor = line.get('ink_bbox', line['bbox'])
            error.fit_ratio = min(target_w / max(ink_width, 1), target_h / max(ink_height, 1),
                                  (width - anchor[0]) / max(ink_width, 1), (height - anchor[1]) / max(ink_height, 1))
            return error
        if ink_width > target_w + 2 or ink_height > target_h + height_tolerance(target_h):
            raise overflow([name for name, actual, target, tolerance in [('width', ink_width, target_w, 2), ('height', ink_height, target_h, height_tolerance(target_h))] if actual > target+tolerance])
        anchor_x, anchor_y, anchor_w, _ = line.get('ink_bbox', line['bbox'])
        # 局部文字按可见片段定位，不能用缺失后的长度重新居中或右对齐。
        offset = 0 if line.get('content_status') == 'partial' else {'left': 0, 'center': (anchor_w - ink_width) / 2, 'right': anchor_w - ink_width}[line.get('align', 'left')]
        group = next(group for group in groups if line_index in group)
        reference_top = ink_top if 'ink_bbox' in line else min(layouts[i][1][1] for i in group)
        x = anchor_x + offset - ink_left
        baseline = line.get('baseline_y', anchor_y - reference_top)
        replaced_font = any(span.get('font_substitution') for span, _, _ in measurements)
        if (replaced_font or line.get('normalize_candidate_size') or line.get('candidate_size_adjustment')
                or line.get('ink_bbox_source') == 'source_pixels'):
            baseline = anchor_y - reference_top
            line = {**line, 'baseline_source': 'source_ink_top' if line.get('ink_bbox_source') == 'source_pixels' else 'candidate_ink_top'}
        offset = line.get('render_offset_px', [0, 0])
        x += offset[0]; baseline += offset[1]
        tolerance = min(2, max(.5, line['font_size_px'] * .1))
        dx = max(0, -(x + ink_left)) - max(0, x + ink_right - width)
        dy = max(0, -(baseline + ink_top)) - max(0, baseline + ink_bottom - height)
        if max(abs(dx), abs(dy)) <= tolerance and ink_width <= width and ink_height <= height:
            x += dx; baseline += dy
            if max(abs(dx), abs(dy)) > 1e-6:
                line = {**line, 'boundary_adjustment': {'dx': dx, 'dy': dy, 'tolerance_px': tolerance}}
        # 消除坐标运算的浮点尾差，不放宽真实像素越界。
        epsilon = 1e-6
        if x + ink_left < -epsilon or baseline + ink_top < -epsilon or x + ink_right > width + .5 + epsilon or baseline + ink_bottom > height + .5 + epsilon:
            raise overflow(['canvas'])
        line_image = Image.new('RGBA', (width, height))
        draw = ImageDraw.Draw(line_image)
        span_features = lambda span: _vertical_features(span) if span.get('vertical_glyph') and pillow_features.check_feature('raqm') else features

        def draw_fill(target, span, face, offset, fill):
            spacing = span.get('letter_spacing_px', 0)
            if spacing or span.get('word_spacing_px'):
                for part,pen,_ in text_effects.spaced_pieces(span,face,span_features(span)):
                    target.text((x+offset+pen,baseline+span['baseline_offset_px']),part,font=face,fill=fill,
                                anchor='ls',features=None if spacing else span_features(span))
            else:
                target.text((x + offset, baseline + span['baseline_offset_px']), span['text'], font=face, fill=fill, anchor='ls', features=span_features(span))
        for span, face, offset in measurements:
            if span.get('emoji'):
                box = span['glyph_ink_bbox']
                line_image.alpha_composite(face, (round(x + offset + box[0]), round(baseline + span['baseline_offset_px'] + box[1])))
            else:
                draw_fill(draw, span, face, offset, span['color'])
        image.alpha_composite(line_image)
        # 本体只用于定位和测量；效果另绘到独立图层，不改变本体位置。
        paint = text_effects.paint_line((width, height), [
            (span, face, offset, advance, fonts[span['font_key']], span_features(span))
            for (span, face, offset), advance in zip(measurements, line_advances[line_index])],
            x, baseline, draw_fill, line_image.getbbox(), line.get('fill_gradient')) if text_effects.has_paint(line) else None
        rendered.append({**line, **{key: value for key, value in measurements[0][0].items() if key not in ('text', 'start', 'end', 'x_offset', 'baseline_shift_px', 'vertical_align', 'baseline_offset_px')}, 'x': x, 'baseline': baseline,
                         'layout_content': line['text'], 'rendered_ink_bbox': [x + ink_left, baseline + ink_top, ink_width, ink_height],
                         'style_runs': [span for span, _, _ in measurements], '_image': line_image, **({'_paint_image': paint} if paint else {})})
    if not image.getbbox():
        raise FontFailure('empty_text_render')
    return image, rendered
