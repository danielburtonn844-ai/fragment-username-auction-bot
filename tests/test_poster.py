import io
import unittest
from unittest.mock import patch

from PIL import Image
from spb import poster


class PosterTests(unittest.TestCase):
    def test_rendered_jpeg_dimensions_and_cache(self):
        first = poster.render('beijing')
        second = poster.render('beijing')
        self.assertIs(first, second)
        with Image.open(io.BytesIO(first)) as image:
            self.assertEqual(image.size, (1080, 594))
            self.assertEqual(image.format, 'JPEG')
            image.load()

    def test_missing_system_fonts_have_a_working_fallback(self):
        poster.render.cache_clear()
        with patch.object(poster, 'FONT_NAME', None), patch.object(poster, 'FONT_SUB', None):
            image = poster.render('shanghai')
        with Image.open(io.BytesIO(image)) as decoded:
            self.assertEqual(decoded.size, (1080, 594))
        poster.render.cache_clear()

    def test_username_input_is_bounded(self):
        for name in ('', '<bad>', 'a' * 33):
            with self.assertRaises(ValueError):
                poster.render(name)
