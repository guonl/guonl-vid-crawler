from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from vidc.config import Config
from vidc.core.cookies import _parse_netscape, playwright_cookies
from vidc.core.downloader import (
    _Logger, _recover_postprocessing, _select_variant, format_selector, normalize_subs,
)
from vidc.core.organizer import place, preview_path, render_relative
from vidc.core.trash import _unique_path, move_to_trash
from vidc.util import fmt_upload_date, sanitize_component


class SanitizeTests(unittest.TestCase):
    def test_invalid_characters(self):
        self.assertEqual(sanitize_component('a/b\\c:d*e?f"g<h>i|j'), "a_b_c_d_e_f_g_h_i_j")

    def test_reserved_name(self):
        self.assertEqual(sanitize_component("CON"), "_CON")

    def test_long_name(self):
        value = sanitize_component("x" * 300, maxlen=50)
        self.assertEqual(len(value), 50)

    def test_empty(self):
        self.assertEqual(sanitize_component("   "), "untitled")


class TemplateTests(unittest.TestCase):
    def test_render(self):
        info = {
            "extractor_key": "Youtube",
            "uploader": "Channel",
            "upload_date": "20240102",
            "title": "Hello / World",
            "id": "abc",
        }
        rel = render_relative(info, "{site}/{uploader}/{upload_date}_{title} [{id}]", "mp4")
        self.assertEqual(str(rel), "YouTube/Channel/2024-01-02_Hello _ World [abc]")

    def test_unknown_field_is_empty(self):
        rel = render_relative({"title": "t", "id": "1"}, "{site}/{title}", "mp4")
        self.assertEqual(str(rel), "Other/t")

    def test_preview_path_inside_download_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config(Path(tmp) / "config.toml")
            cfg.set("download.dir", tmp)
            path = preview_path({"title": "x", "id": "1"}, cfg)
            self.assertTrue(str(path).startswith(str(Path(tmp).resolve())))
            self.assertTrue(path.endswith(".mp4"))

    def test_upload_date(self):
        self.assertEqual(fmt_upload_date("20240102"), "2024-01-02")


class PlaceTests(unittest.TestCase):
    def test_moves_and_dedupes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = Config(root / "config.toml")
            cfg.set("download.dir", str(root / "out"))

            staging = root / "staging"
            staging.mkdir()
            source = staging / "v.mp4"
            source.write_bytes(b"hello")

            info = {"title": "视频", "id": "1", "extractor_key": "test", "uploader": "u"}
            final, duplicate = place(source, info, cfg)
            self.assertFalse(duplicate)
            self.assertTrue(final.exists())
            self.assertEqual(final.read_bytes(), b"hello")

            staging.mkdir(exist_ok=True)
            second = staging / "v.mp4"
            second.write_bytes(b"hello")
            again, duplicate = place(second, info, cfg)
            self.assertTrue(duplicate)
            self.assertEqual(again, final)

            third = staging / "v.mp4"
            third.write_bytes(b"different")
            other, duplicate = place(third, info, cfg)
            self.assertFalse(duplicate)
            self.assertNotEqual(other, final)
            self.assertIn("(2)", other.name)


class FormatTests(unittest.TestCase):
    def test_presets(self):
        self.assertIn("height<=1080", format_selector("1080p"))
        self.assertEqual(format_selector("audio"), "bestaudio/best")
        self.assertEqual(format_selector("best"), "bv*+ba/b")
        self.assertIn("height<=720", format_selector("720p", audio_only=False))


class SubtitleTests(unittest.TestCase):
    def test_empty_json_list_from_database(self):
        # regression: task["subs"] comes back from SQLite as the string "[]"
        self.assertEqual(normalize_subs("[]"), [])
        self.assertEqual(normalize_subs('["zh", "en"]'), ["zh", "en"])
        self.assertEqual(normalize_subs("zh,en"), ["zh", "en"])
        self.assertEqual(normalize_subs(None), [])
        self.assertEqual(normalize_subs(["all"]), ["all"])


class PostprocessRecoveryTests(unittest.TestCase):
    def test_recovers_when_only_embedding_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            staging = Path(tmp)
            media = staging / "abc123.mp4"
            media.write_bytes(b"x" * 128)
            exc = Exception(
                "ERROR: Postprocessing: Unable to embed using ffprobe & ffmpeg; "
                "ffprobe not found."
            )
            result = _recover_postprocessing(exc, staging, {"title": "t"}, _Logger())
            self.assertIsNotNone(result)
            self.assertEqual(result.path, media)
            self.assertIn("后处理失败", result.warning)

    def test_does_not_recover_merge_failures(self):
        with tempfile.TemporaryDirectory() as tmp:
            staging = Path(tmp)
            (staging / "abc.mp4").write_bytes(b"x" * 128)
            exc = Exception("ERROR: Postprocessing: ffmpeg exited with code 1 (Merger)")
            self.assertIsNone(_recover_postprocessing(exc, staging, {}, _Logger()))


class StreamRangeTests(unittest.TestCase):
    def test_range_forms(self):
        from vidc.server.app import _parse_range

        self.assertEqual(_parse_range("bytes=0-99", 1000), (0, 99))
        self.assertEqual(_parse_range("bytes=500-", 1000), (500, 999))
        self.assertEqual(_parse_range("bytes=-100", 1000), (900, 999))
        self.assertEqual(_parse_range("bytes=0-5000", 1000), (0, 999))
        self.assertIsNone(_parse_range("", 1000))
        self.assertIsNone(_parse_range("bytes=5000-", 1000))
        self.assertIsNone(_parse_range("bytes=abc", 1000))


class CoverTests(unittest.TestCase):
    def test_image_mime_sniffing(self):
        from vidc.core.thumbs import image_mime

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            jpeg = root / "a.jpg"
            jpeg.write_bytes(b"\xff\xd8\xff\xe0" + b"0" * 32)
            self.assertEqual(image_mime(jpeg), "image/jpeg")

            png = root / "b.jpg"  # extension is ignored, bytes win
            png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
            self.assertEqual(image_mime(png), "image/png")

            webp = root / "c.jpg"
            webp.write_bytes(b"RIFF" + b"\x00\x00\x00\x00" + b"WEBPVP8 ")
            self.assertEqual(image_mime(webp), "image/webp")

            avif = root / "d.jpg"
            avif.write_bytes(b"\x00\x00\x00\x1cftypavif" + b"0" * 32)
            self.assertEqual(image_mime(avif), "image/avif")


class CookieTests(unittest.TestCase):
    def test_parse_netscape(self):
        text = (
            "# Netscape HTTP Cookie File\n"
            ".bilibili.com\tTRUE\t/\tFALSE\t4102444800\tSESSDATA\tvalue\n"
        )
        cookies = _parse_netscape(text)
        self.assertEqual(len(cookies), 1)
        self.assertEqual(cookies[0]["name"], "SESSDATA")
        self.assertEqual(cookies[0]["domain"], ".bilibili.com")


class PlaywrightCookieTests(unittest.TestCase):
    def test_netscape_to_playwright(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "douyin.txt"
            path.write_text(
                "# Netscape HTTP Cookie File\n"
                ".douyin.com\tTRUE\t/\tTRUE\t1800000000\tttwid\tvalue\n"
            )
            cookies = playwright_cookies(str(path))
            self.assertEqual(len(cookies), 1)
            self.assertEqual(cookies[0]["name"], "ttwid")
            self.assertEqual(cookies[0]["domain"], ".douyin.com")
            self.assertTrue(cookies[0]["secure"])
            self.assertEqual(cookies[0]["expires"], 1800000000)


class TrashTests(unittest.TestCase):
    def test_unique_name_when_name_taken(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.mp4").write_text("1")
            self.assertEqual(_unique_path(root, "a.mp4").name, "a 2.mp4")

    def test_move_to_trash_uses_home_trash(self):
        import os
        import sys

        if sys.platform != "darwin":
            self.skipTest("仅验证 macOS 回收站路径")
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            home.mkdir()
            source = Path(tmp) / "clip.mp4"
            source.write_text("x")
            old = os.environ.get("HOME")
            os.environ["HOME"] = str(home)
            try:
                target = move_to_trash(source)
            finally:
                if old is None:
                    os.environ.pop("HOME", None)
                else:
                    os.environ["HOME"] = old
            self.assertFalse(source.exists())
            self.assertTrue(target.exists())
            self.assertEqual(target.parent, home / ".Trash")


class DouyinVariantTests(unittest.TestCase):
    DETAIL = {
        "video": {
            "bit_rate": [
                {
                    "gear_name": "normal_1080_0", "bit_rate": 1777000, "is_h265": 0,
                    "video_extra": '{"definition": "高清 1080P"}',
                    "play_addr": {"width": 1920, "height": 1080, "data_size": 34757469,
                                  "url_list": ["https://v.example/1080.mp4"]},
                },
                {
                    "gear_name": "normal_720_0", "bit_rate": 1094000, "is_h265": 0,
                    "video_extra": '{"definition": "高清 720P"}',
                    "play_addr": {"width": 1280, "height": 720, "data_size": 21401224,
                                  "url_list": ["https://v.example/720.mp4"]},
                },
                {
                    "gear_name": "normal_540_0", "bit_rate": 999000, "is_h265": 0,
                    "video_extra": '{"definition": "标清 540P"}',
                    "play_addr": {"width": 1024, "height": 576, "data_size": 19550283,
                                  "url_list": ["https://v.example/576.mp4"]},
                },
                {
                    "gear_name": "lower_540_0", "bit_rate": 600000, "is_h265": 0,
                    "video_extra": '{"definition": "标清 540P"}',
                    "play_addr": {"width": 1024, "height": 576, "data_size": 13000000,
                                  "url_list": ["https://v.example/576-low.mp4"]},
                },
            ]
        }
    }

    def test_variants_dedupe_by_height_and_sort_desc(self):
        from vidc.resolve.adapters.douyin import _variants_from_detail

        variants = _variants_from_detail(self.DETAIL)
        self.assertEqual([v["height"] for v in variants], [1080, 720, 576])
        self.assertEqual(variants[2]["url"], "https://v.example/576.mp4")

    def test_select_variant_follows_requested_height(self):
        from vidc.resolve.adapters.douyin import _variants_from_detail

        variants = _variants_from_detail(self.DETAIL)
        self.assertEqual(_select_variant(variants, "1080p")["height"], 1080)
        self.assertEqual(_select_variant(variants, "720p")["height"], 720)
        self.assertEqual(_select_variant(variants, "480p")["height"], 576)
        self.assertEqual(_select_variant(variants, "2160p")["height"], 1080)
        self.assertEqual(_select_variant(variants, "best")["height"], 1080)
        self.assertEqual(_select_variant(variants, "audio", True)["height"], 1080)
        self.assertIsNone(_select_variant([], "1080p"))


if __name__ == "__main__":
    unittest.main()
