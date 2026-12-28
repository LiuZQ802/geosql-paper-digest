"""Source previews from small, deterministic PDF fixtures generated in memory."""
import unittest
from concurrent.futures import ThreadPoolExecutor

import fitz

from scholar.paper_pdf import preview


def _source_image():
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 300, 200), False)
    pix.set_rect(pix.irect, (24, 72, 120))
    return pix.tobytes("png")


class PreviewTests(unittest.TestCase):
    def test_captioned_png_after_publisher_page(self):
        with fitz.open() as doc:
            page = doc.new_page()
            page.insert_text((70, 110), "To cite this article")
            page.insert_image((30, 30, 110, 90), stream=_source_image())
            page = doc.new_page()
            page.insert_text((70, 100), "Sample paper")
            page.insert_image((60, 200, 510, 500), stream=_source_image())
            page.insert_text((70, 526), "Figure 1: Test data")
            image, label = preview(doc.tobytes())
        self.assertEqual(label, "原文图 · 第 2 页")
        self.assertTrue(image.startswith(b"\x89PNG"))
        pix = fitz.Pixmap(image)
        self.assertEqual(pix.pixel(pix.width // 2, pix.height // 2), (24, 72, 120))
        self.assertLessEqual(max(pix.width, pix.height), 1600)

    def test_vector_graphic_in_right_column_excludes_left(self):
        with fitz.open() as doc:
            page = doc.new_page(width=600, height=800)
            page.draw_rect((20, 105, 260, 380), fill=(1, 0, 0))
            for i in range(6):
                x = 315 + 40 * i
                page.draw_rect((x, 180, x + 34, 370), fill=(0, 0, 1))
            page.insert_text((318, 391), "Fig. 1. Measured rates")
            image, label = preview(doc.tobytes())
        self.assertEqual(label, "原文图 · 第 1 页")
        pix = fitz.Pixmap(image)
        self.assertLess(pix.width / pix.height, 1.4)
        self.assertEqual(pix.pixel(pix.width // 4, pix.height // 2), (0, 0, 255))

    def test_text_only_and_tiny_logo_fall_back_to_title_page(self):
        with fitz.open() as doc:
            page = doc.new_page()
            page.insert_text((70, 80), "View related articles")
            page = doc.new_page()
            page.insert_text((70, 110), "Title page")
            page.insert_image((35, 50, 95, 90), stream=_source_image())
            pdf = doc.tobytes()
        with ThreadPoolExecutor(max_workers=3) as pool:
            outputs = list(pool.map(preview, [pdf] * 3))
        self.assertEqual(len(set(outputs)), 1)
        self.assertEqual(outputs[0][1], "论文首页 · 第 2 页")

    def test_page_dimension_limit_and_no_scan_past_eighth_page(self):
        with fitz.open() as doc:
            for _ in range(8):
                doc.new_page(width=3000, height=5000)
            doc.new_page().insert_image((60, 200, 510, 500), stream=_source_image())
            image, label = preview(doc.tobytes())
        self.assertEqual(label, "论文首页")
        pix = fitz.Pixmap(image)
        self.assertLessEqual(max(pix.width, pix.height), 1600)

    def test_invalid_or_locked_pdf(self):
        with fitz.open() as doc:
            doc.new_page()
            locked = doc.tobytes(encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="locked")
        for source in [b"", b"%PDF-broken", b"<html>", locked]:
            with self.assertRaises(ValueError):
                preview(source)
