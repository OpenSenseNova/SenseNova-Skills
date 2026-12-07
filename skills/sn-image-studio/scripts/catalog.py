"""Load and publish image cases shared by the webpage and host Agent."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import shutil
import tempfile
from pathlib import Path

from studio_errors import StudioError

WEB_DIR = Path(__file__).resolve().parents[1] / "assets" / "web"
CATALOG_PATH = WEB_DIR / "catalog-prompts.json"
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}
PREVIEW_LONG_EDGE = 1600
PREVIEW_QUALITY = 85
PUBLIC_CASE_FIELDS = {
    "name", "category", "mode", "style", "suggestion", "originalPrompt", "promptLocales",
    "format", "preview", "before", "beforeLabel", "inputImages", "requiredInputs", "width", "height",
    "archived", "sourceLabel", "source",
}


def example_paths(item):
    paths = [item.get("preview")]
    if item.get("before") is not None:
        paths.append(item["before"])
    paths.extend(path for path in item.get("inputImages", [])
                 if isinstance(path, str) and path.startswith("assets/"))
    if "alternateExample" in item:
        alternate = item["alternateExample"]
        if item.get("mode") != "edit" or not item.get("before") or not isinstance(alternate, dict):
            raise ValueError("第二组样例须与图片编辑案例的原图和结果配套。")
        paths.extend((alternate.get("before"), alternate.get("preview")))
    return paths


def example_asset_path(case_id, web_dir, value):
    if not isinstance(value, str) or not value.startswith("assets/"):
        raise ValueError(f"{case_id}: 样例图片须指向 assets/ 内的本地图片。")
    path = (web_dir / value).resolve()
    if not path.is_relative_to((web_dir / "assets").resolve()) or not path.is_file() or path.suffix.lower() not in IMAGE_EXTENSIONS:
        raise ValueError(f"{case_id}: {value} 图片不存在或格式不支持。")
    return path


def replace_example_paths(item, replacements):
    for example in (item, item.get("alternateExample", {})):
        for key in ("preview", "before"):
            if key in example:
                example[key] = replacements.get(example[key], example[key])
    if "inputImages" in item:
        item["inputImages"] = [replacements.get(path, path) if isinstance(path, str) else path
                               for path in item["inputImages"]]


def compress_preview(source, *, reuse_webp=False):
    """Encode a display image, or return None when reusing a published WebP."""
    from PIL import Image, ImageOps

    if source.suffix.lower() not in IMAGE_EXTENSIONS:
        raise ValueError("案例样例图须为 PNG、JPG 或 WebP。")
    try:
        with Image.open(source, formats=["PNG", "JPEG", "WEBP"]) as image:
            fits = max(image.size) <= PREVIEW_LONG_EDGE
            small_webp = image.format == "WEBP" and fits and image.getexif().get(274, 1) == 1
            if reuse_webp and small_webp:
                return None

            options = {"format": "WEBP", "quality": PREVIEW_QUALITY, "method": 4}
            if image.mode in {"RGB", "RGBA", "P", "PA"}:
                options["icc_profile"] = image.info.get("icc_profile")
            loop = image.info.get("loop", 0)
            frames, durations = [], []
            # An APNG default image is a poster outside the animation.
            for index in range(int(bool(image.info.get("default_image"))), getattr(image, "n_frames", 1)):
                image.seek(index)
                frame = ImageOps.exif_transpose(image)
                mode = "RGBA" if frame.has_transparency_data else "RGB"
                if frame.mode != mode:
                    frame = frame.convert(mode)
                frame.thumbnail((PREVIEW_LONG_EDGE, PREVIEW_LONG_EDGE), Image.Resampling.LANCZOS)
                frames.append(frame)
                durations.append(image.info.get("duration", 0))
            if len(frames) > 1:
                options.update(save_all=True, append_images=frames[1:], duration=durations, loop=loop)
            encoded = io.BytesIO()
            frames[0].save(encoded, **options)
    except Image.DecompressionBombError as exc:
        raise ValueError(f"案例样例图的像素数过大：{source.name}") from exc
    if small_webp and encoded.tell() >= source.stat().st_size:
        return source.read_bytes()
    return encoded.getvalue()


def stage_preview(staging, content):
    name = hashlib.sha256(content).hexdigest()[:24] + ".webp"
    path = f"assets/{name}"
    (staging / path).write_bytes(content)
    return path


def stage_case_images(case_id, item, supplied, published_paths, web_dir, staging, *, input_images=()):
    if not isinstance(item["inputImages"], list):
        raise ValueError(f"{case_id}: inputImages 须为示例输入图列表。")
    (staging / "assets").mkdir()
    assets_dir = (web_dir / "assets").resolve()
    new_paths = set()
    for key, source in supplied.items():
        if source is None:
            continue
        ref = stage_preview(staging, compress_preview(source))
        new_paths.add(ref)
        if key == "before":
            aliases = [item.get("before")]
            resolved = source.resolve()
            if resolved.is_relative_to(assets_dir):
                aliases.append("assets/" + resolved.relative_to(assets_dir).as_posix())
            item["inputImages"] = [ref if isinstance(path, str) and path in aliases else path
                                   for path in item["inputImages"]]
        item[key] = ref
    if input_images:
        added = [stage_preview(staging, compress_preview(source)) for source in input_images]
        new_paths.update(added)
        refs = item["inputImages"] + added
        before = item.get("before")
        if before and before not in refs:
            refs.insert(0, before)
        elif not before and item.get("mode") == "edit":
            item["before"] = next(path for path in refs if isinstance(path, str) and path.startswith("assets/"))
        item["inputImages"] = refs
    replacements = {}
    for path in example_paths(item):
        if isinstance(path, str) and (path in new_paths or path in replacements):
            continue
        source = example_asset_path(case_id, web_dir, path)
        content = compress_preview(source, reuse_webp=path in published_paths)
        if content is None:
            ref = "assets/" + source.relative_to(assets_dir).as_posix()
            target = staging / ref
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
        else:
            ref = stage_preview(staging, content)
            new_paths.add(ref)
        replacements[path] = ref
    replace_example_paths(item, replacements)
    return new_paths


def validate_case(case_id, item, web_dir=WEB_DIR):
    if not isinstance(case_id, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", case_id):
        raise ValueError("案例 ID 请使用小写字母、数字和连字符，最多 64 字符。")
    if not isinstance(item, dict):
        raise ValueError(f"{case_id}: 案例必须为 JSON 对象。")
    for key in ("name", "category", "style", "suggestion", "originalPrompt", "sourceLabel"):
        value = item.get(key)
        if not isinstance(value, str) or not value.strip() or len(value) > (64000 if key == "originalPrompt" else 2000):
            raise ValueError(f"{case_id}: 请填写有效的 {key}。")
    if "promptLocales" in item:
        prompts = item["promptLocales"]
        if not isinstance(prompts, dict) or set(prompts) != {"zh-CN", "en"} or any(
                not isinstance(value, str) or not value.strip() or len(value) > 64000 for value in prompts.values()):
            raise ValueError(f"{case_id}: promptLocales 须包含完整的 zh-CN 和 en Prompt。")
        info = item.get("promptLocalization", {})
        digest = hashlib.sha256(item["originalPrompt"].encode()).hexdigest()
        if not isinstance(info, dict) or info.get("sourceLanguage") not in ("zh-CN", "en") or info.get("sourceSha256") != digest:
            raise ValueError(f"{case_id}: Prompt 翻译来源已变更，请核对两种语言后更新来源哈希。")
        literals = info.get("preservedText")
        if not isinstance(literals, list) or any(not isinstance(text, str) or not text or
                any(text not in prompt for prompt in [item["originalPrompt"], *prompts.values()]) for text in literals):
            raise ValueError(f"{case_id}: 双语 Prompt 须原样保留 preservedText 中的画内文字。")
    if item.get("mode") not in {"generate", "edit"}:
        raise ValueError(f"{case_id}: mode 须为 generate 或 edit。")
    if type(item.get("archived", False)) is not bool:
        raise ValueError(f"{case_id}: archived 须为布尔值。")
    if not isinstance(item.get("inputImages", []), list):
        raise ValueError(f"{case_id}: inputImages 须为示例输入图列表。")
    for value in example_paths(item):
        example_asset_path(case_id, web_dir, value)
    count = item.get("requiredInputs", 0)
    if type(count) is not int or not 0 <= count <= 10 or (item["mode"] == "edit" and count < 1):
        raise ValueError(f"{case_id}: requiredInputs 无效。")
    for key in ("width", "height"):
        if key in item and (type(item[key]) is not int or not 1 <= item[key] <= 20000):
            raise ValueError(f"{case_id}: {key} 无效。")
    if ("width" in item) != ("height" in item):
        raise ValueError(f"{case_id}: width 和 height 请同时填写。")
    recipe = item.get("recipe")
    if not isinstance(recipe, dict) or not isinstance(recipe.get("effect"), str) or not recipe["effect"].strip():
        raise ValueError(f"{case_id}: 请填写 recipe.effect。")
    for key in ("preserve", "editable", "checks", "inputRoles"):
        values = recipe.get(key)
        if not isinstance(values, list) or len(values) > 30 or any(not isinstance(x, str) or not x.strip() or len(x) > 2000 for x in values):
            raise ValueError(f"{case_id}: recipe.{key} 须为文字列表。")
    if len(recipe["inputRoles"]) < count:
        raise ValueError(f"{case_id}: 请说明每张必要输入图的角色。")
    return item


def load_catalog(path=CATALOG_PATH):
    path = Path(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("version") != 2 or not isinstance(data.get("templates"), dict) or not data["templates"]:
        raise ValueError("案例库须为 version=2 且包含非空 templates 对象。")
    for case_id, item in data["templates"].items():
        validate_case(case_id, item, path.parent)
    return data


def case_revision(item):
    return hashlib.sha256(json.dumps({k: v for k, v in item.items() if k != "revision"},
                                    sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def public_catalog(data):
    """Expose only fields used to select, edit, attribute, and run an example."""
    templates = {}
    for case_id, item in data["templates"].items():
        public = {key: value for key, value in item.items() if key in PUBLIC_CASE_FIELDS}
        public["recipe"] = {key: item["recipe"][key] for key in ("effect", "preserve", "editable", "inputRoles", "checks")}
        if "promptLocalization" in item:
            public["promptLocalization"] = {"sourceLanguage": item["promptLocalization"]["sourceLanguage"]}
        public["revision"] = case_revision(item)
        templates[case_id] = public
    return {"version": data["version"], "templates": templates}


def case_context(case_id, path=CATALOG_PATH):
    item = load_catalog(path)["templates"].get(case_id)
    if item is None:
        raise StudioError("caseNotFound", "案例不存在，请刷新页面后重新选择。")
    digest = case_revision(item)
    return {"id": case_id, "revision": digest, "name": item["name"], "mode": item["mode"],
            "style": item["style"], "source_label": item["sourceLabel"],
            "required_inputs": item["requiredInputs"], "recipe": item["recipe"],
            "width": item.get("width"), "height": item.get("height"),
            "sample_image_role": "preview_only"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("validate")
    add = sub.add_parser("add", help="Publish a supplied prompt and effect image as a case")
    add.add_argument("--case-file", required=True, type=Path)
    add.add_argument("--prompt-file", required=True, type=Path)
    add.add_argument("--preview", required=True, type=Path)
    add.add_argument("--before", type=Path)
    add.add_argument("--input-image", action="append", type=Path,
                     help="Supply an additional example input image. Repeat in display order.")
    add.add_argument("--replace", action="store_true")
    args = parser.parse_args()
    try:
        data = load_catalog(CATALOG_PATH)
        if args.command == "validate":
            print(json.dumps({"status": "ok", "cases": len(data["templates"])}, ensure_ascii=False))
            return 0
        item = json.loads(args.case_file.read_text(encoding="utf-8"))
        case_id = item.pop("id")
        if case_id in data["templates"] and not args.replace:
            raise ValueError("案例 ID 已存在；需要替换时显式加 --replace。")
        item["originalPrompt"] = args.prompt_file.read_text(encoding="utf-8")
        item.setdefault("inputImages", [])
        item.setdefault("requiredInputs", 0)
        web_dir = CATALOG_PATH.parent
        published_paths = {path for case in data["templates"].values() for path in example_paths(case)}
        with tempfile.TemporaryDirectory(prefix=".catalog-", dir=web_dir) as tmp:
            staging = Path(tmp)
            new_paths = stage_case_images(case_id, item, {"preview": args.preview, "before": args.before},
                                          published_paths, web_dir, staging, input_images=args.input_image)
            validate_case(case_id, item, staging)
            # Get the current catalog after encoding, before publishing new assets.
            data = load_catalog(CATALOG_PATH)
            if case_id in data["templates"] and not args.replace:
                raise ValueError("案例 ID 已存在；需要替换时显式加 --replace。")
            data["templates"][case_id] = item
            temporary = staging / CATALOG_PATH.name
            temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            for path in new_paths:
                if not (web_dir / path).exists():
                    (staging / path).replace(web_dir / path)
            temporary.replace(CATALOG_PATH)
        print(json.dumps({"status": "ok", "id": case_id, "cases": len(data["templates"])}, ensure_ascii=False))
        return 0
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(json.dumps({"status": "failed", "error": str(exc)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
