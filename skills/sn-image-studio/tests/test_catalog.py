import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

sys.path.insert(0, str(Path(__file__).parents[1] / 'scripts'))
import catalog


class CatalogTests(unittest.TestCase):
    def test_publishing_a_supplied_case_preserves_prompt_and_existing_cases(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            web = root / 'web'
            (web / 'assets').mkdir(parents=True)
            # Isolate the publication target; never mutate the repository's gallery.
            preview = root / 'effect.png'
            Image.new('RGBA', (2000, 1000), (225, 80, 50, 96)).save(preview)
            existing_image = web / 'assets' / 'existing.png'
            Image.new('RGB', (30, 20)).save(existing_image)
            existing_bytes = existing_image.read_bytes()
            existing = {'name': '原案例', 'category': '纸雕', 'style': '纸张层次', 'suggestion': '画桂林',
                        'originalPrompt': 'Existing', 'sourceLabel': '测试素材', 'mode': 'generate',
                        'preview': 'assets/existing.png', 'requiredInputs': 0,
                        'recipe': {'effect': '纸雕山水', 'preserve': ['纸纤维'], 'editable': ['主题'],
                                   'inputRoles': [], 'checks': ['层次清楚']}}
            path = web / 'catalog-prompts.json'
            path.write_text(json.dumps({'version': 2, 'templates': {'existing': existing}}))
            prompt = root / 'prompt.txt'
            exact_prompt = '  Draw a paper landscape.\n标题准确写“桂林”。\n'
            prompt.write_text(exact_prompt)
            case_file = root / 'case.json'
            case_file.write_text(json.dumps({**existing, 'id': 'new-case', 'name': '新案例', 'width': 2000, 'height': 1000}))
            argv = ['catalog.py', 'add', '--case-file', str(case_file), '--prompt-file', str(prompt), '--preview', str(preview)]
            with mock.patch.object(catalog, 'CATALOG_PATH', path), \
                    mock.patch.object(sys, 'argv', argv), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(catalog.main(), 0)
                published = catalog.load_catalog(path)
                new_case = published['templates']['new-case']
                self.assertEqual(new_case['originalPrompt'], exact_prompt)
                self.assertEqual((new_case['width'], new_case['height']), (2000, 1000))
                self.assertEqual(published['templates']['existing'], existing)
                self.assertEqual(existing_image.read_bytes(), existing_bytes)
                rendered = web / new_case['preview']
                self.assertEqual(rendered.suffix, '.webp')
                with Image.open(rendered) as image:
                    self.assertEqual((image.format, image.size, image.mode), ('WEBP', (1600, 800), 'RGBA'))
                    self.assertEqual(image.getpixel((500, 500))[3], 96)
                before = path.read_bytes()
                images_before = set((web / 'assets').iterdir())
                self.assertEqual(catalog.main(), 1)  # Duplicate requires an explicit replacement.
                self.assertEqual(path.read_bytes(), before)
                case_file.write_text(json.dumps({**existing, 'id': 'invalid-case', 'mode': 'edit', 'requiredInputs': 2}))
                self.assertEqual(catalog.main(), 1)
                self.assertEqual(path.read_bytes(), before)
                self.assertEqual(set((web / 'assets').iterdir()), images_before)
                preview.write_bytes(b'corrupt image')
                self.assertEqual(catalog.main(), 1)
                self.assertEqual(path.read_bytes(), before)
                self.assertEqual(set((web / 'assets').iterdir()), images_before)

                Image.new('RGB', (40, 35), 'green').save(preview)
                source = root / 'source.jpg'
                extra = root / 'extra.png'
                Image.new('RGB', (2000, 1500), 'blue').save(source)
                Image.new('RGB', (1100, 2300), 'red').save(extra)
                edit = {**existing, 'id': 'edit-case', 'mode': 'edit', 'requiredInputs': 2,
                        'recipe': {**existing['recipe'], 'inputRoles': ['主体', '背景']}}
                case_file.write_text(json.dumps(edit))
                argv.extend(['--before', str(source), '--input-image', str(extra)])
                self.assertEqual(catalog.main(), 0)
                edit = catalog.load_catalog(path)['templates']['edit-case']
                self.assertEqual(edit['before'], edit['inputImages'][0])
                self.assertEqual(len(edit['inputImages']), 2)
                for ref in edit['inputImages']:
                    with Image.open(web / ref) as image:
                        self.assertEqual(image.format, 'WEBP')
                        self.assertEqual(max(image.size), 1600)

    def test_import_compresses_all_example_images_and_reuses_published_previews(self):
        with tempfile.TemporaryDirectory() as tmp:
            web = Path(tmp)
            assets = web / 'assets'
            assets.mkdir()
            staging = web / 'staging'
            staging.mkdir()
            before = web / 'before.jpg'
            jpeg = Image.new('RGB', (2400, 1200), 'blue')
            jpeg.getexif()[274] = 6
            jpeg.save(before, exif=jpeg.getexif())
            preview = web / 'preview.png'
            Image.new('RGB', (180, 120), 'green').save(preview)
            Image.new('RGB', (1800, 1200), 'red').save(assets / 'additional.png')
            Image.new('RGB', (120, 90), 'yellow').save(assets / 'shared.webp')
            item = {'mode': 'edit', 'before': 'assets/old-before.jpg',
                    'inputImages': ['assets/old-before.jpg', 'assets/additional.png'],
                    'alternateExample': {'before': 'assets/shared.webp', 'preview': 'assets/additional.png'}}
            paths = catalog.stage_case_images('edit', item, {'preview': preview, 'before': before},
                                              {'assets/shared.webp'}, web, staging)
            self.assertEqual(len(paths), 3)
            self.assertEqual(item['before'], item['inputImages'][0])
            self.assertEqual(item['inputImages'][1], item['alternateExample']['preview'])
            self.assertEqual(item['alternateExample']['before'], 'assets/shared.webp')
            self.assertEqual((staging / 'assets/shared.webp').read_bytes(), (assets / 'shared.webp').read_bytes())
            for ref, size in [(item['before'], (800, 1600)), (item['preview'], (180, 120)),
                              (item['inputImages'][1], (1600, 1067))]:
                with Image.open(staging / ref) as image:
                    self.assertEqual((image.format, image.size), ('WEBP', size))

    def test_animated_preview_keeps_frames_and_timing(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'animated.png'
            first = Image.new('RGB', (1700, 800), 'red')
            second = Image.new('RGB', first.size, 'blue')
            first.save(path, save_all=True, append_images=[second], duration=[80, 150], loop=2)
            with Image.open(io.BytesIO(catalog.compress_preview(path))) as image:
                self.assertEqual((image.format, image.n_frames, image.size), ('WEBP', 2, (1600, 753)))
                self.assertEqual(image.info['loop'], 2)
                for frame, duration in enumerate([80, 150]):
                    image.seek(frame)
                    image.load()
                    self.assertEqual(image.info['duration'], duration)


if __name__ == '__main__':
    unittest.main()
