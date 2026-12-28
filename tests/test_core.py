from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from vidc.config import Config
from vidc.core.cookies import _parse_netscape, playwright_cookies
from vidc.core.downloader import (
    _Logger, _recover_postprocessing, _select_music_variant, _select_variant,
    format_selector, normalize_subs,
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

    def test_audio_routes_to_music_dir_and_moves_lyrics(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = Config(root / "config.toml")
            cfg.set("download.dir", str(root / "out"))
            cfg.set("download.music_dir", str(root / "music"))

            staging = root / "staging"
            staging.mkdir()
            audio = staging / "song.flac"
            audio.write_bytes(b"flac")
            (staging / "song.lrc").write_text("[00:00.00]line", encoding="utf-8")
            (staging / "song.tlyric.lrc").write_text("[00:00.00]trans", encoding="utf-8")

            info = {
                "title": "一程山路", "id": "1417849873", "extractor_key": "NeteaseMusic",
                "uploader": "毛不易", "upload_date": "20200220",
            }
            final, duplicate = place(audio, info, cfg)
            self.assertFalse(duplicate)
            self.assertEqual(final.suffix, ".flac")
            self.assertTrue(str(final).startswith(str((root / "music").resolve())))
            self.assertIn("NeteaseMusic", final.parts)
            self.assertTrue(final.with_name(final.stem + ".lrc").is_file())
            self.assertTrue(final.with_name(final.stem + ".tlyric.lrc").is_file())

            staging.mkdir(exist_ok=True)
            video = staging / "clip.mp4"
            video.write_bytes(b"mp4")
            placed_video, _ = place(video, {"title": "clip", "id": "2", "extractor_key": "bilibili"}, cfg)
            self.assertTrue(str(placed_video).startswith(str((root / "out").resolve())))

    def test_preview_path_follows_media_kind(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = Config(root / "config.toml")
            cfg.set("download.dir", str(root / "out"))
            cfg.set("download.music_dir", str(root / "music"))
            info = {"title": "song", "id": "1", "extractor_key": "netease"}
            audio_path = preview_path(info, cfg, "flac")
            video_path = preview_path(info, cfg, "mp4")
            self.assertTrue(audio_path.startswith(str((root / "music").resolve())))
            self.assertTrue(audio_path.endswith(".flac"))
            self.assertTrue(video_path.startswith(str((root / "out").resolve())))
            self.assertTrue(video_path.endswith(".mp4"))
            explicit = preview_path(info, cfg, "mp3")
            self.assertTrue(explicit.endswith(".mp3"))


class LyricsSidecarTests(unittest.TestCase):
    def test_writes_lrc_and_translation(self):
        from vidc.core.downloader import Downloader

        with tempfile.TemporaryDirectory() as tmp:
            media = Path(tmp) / "song.mp3"
            media.write_bytes(b"x")
            Downloader._write_lyrics(media, {"lyrics": {
                "lrc": "[00:01.00]你好", "translation": "[00:01.00]hello",
            }})
            self.assertEqual((Path(tmp) / "song.lrc").read_text(encoding="utf-8").strip(), "[00:01.00]你好")
            self.assertEqual((Path(tmp) / "song.tlyric.lrc").read_text(encoding="utf-8").strip(), "[00:01.00]hello")

    def test_skips_when_missing_or_identical(self):
        from vidc.core.downloader import Downloader

        with tempfile.TemporaryDirectory() as tmp:
            media = Path(tmp) / "song.mp3"
            media.write_bytes(b"x")
            Downloader._write_lyrics(media, {})
            Downloader._write_lyrics(media, {"lyrics": {"lrc": "[00:01.00]same", "translation": "[00:01.00]same"}})
            self.assertTrue((Path(tmp) / "song.lrc").is_file())
            self.assertFalse((Path(tmp) / "song.tlyric.lrc").exists())


class MusicDownloadLyricsTests(unittest.TestCase):
    def test_refetches_lyrics_when_task_has_none(self):
        from unittest import mock
        from vidc.core.downloader import Downloader

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = Config(root / "config.toml")
            cfg.set("format.embed_metadata", False)
            cfg.set("format.embed_thumbnail", False)
            task = {
                "id": "t1", "staging_dir": str(root), "format_selector": "exhigh",
                "meta": {"http_headers": {}}, "site": "NeteaseMusic", "title": "慌啥子嘛",
            }
            music = {
                "provider": "netease", "id": "3451961424", "title": "慌啥子嘛",
                "artists": "村口吴老二", "lyrics": {},
                "variants": [{
                    "level": "exhigh", "ext": "mp3", "size": 5,
                    "url": "https://m.example/s.mp3",
                }],
            }

            def fake_stream(url, dest, headers, control, on_bytes):
                dest.write_bytes(b"audio")

            with mock.patch("vidc.core.downloader._stream_to_file", fake_stream), \
                 mock.patch("vidc.resolve.adapters.netease.fresh_variants", return_value=[]), \
                 mock.patch("vidc.resolve.adapters.netease.fresh_variant", return_value=None), \
                 mock.patch(
                     "vidc.resolve.adapters.netease.fresh_lyrics",
                     return_value={"lrc": "[00:01.00]fresh"},
                 ):
                result = Downloader(cfg)._download_music(
                    task, music, None, lambda *_: None, lambda *_: None
                )

            self.assertTrue(result.path.exists())
            lrc = result.path.with_name(result.path.stem + ".lrc")
            self.assertEqual(lrc.read_text(encoding="utf-8").strip(), "[00:01.00]fresh")


class MusicFreshVariantsTests(unittest.TestCase):
    def test_refresh_reselects_higher_quality(self):
        from unittest import mock

        from vidc.core.downloader import Downloader

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = Config(root / "config.toml")
            cfg.set("format.embed_metadata", False)
            cfg.set("format.embed_thumbnail", False)
            task = {
                "id": "t1", "staging_dir": str(root), "format_selector": "lossless",
                "meta": {"http_headers": {}}, "site": "QQMusic", "title": "卡农",
            }
            music = {
                "provider": "qqmusic", "id": "001HNiTl2PL9SL", "title": "卡农",
                "artists": "文武贝", "lyrics": {"lrc": "[00:01.00]x"},
                "variants": [{
                    "level": "higher", "ext": "ogg", "size": 5,
                    "url": "https://old/192.ogg",
                }],
            }
            used = {}

            def fake_stream(url, dest, headers, control, on_bytes):
                used["url"] = url
                dest.write_bytes(b"audio")

            class Adapter:
                @staticmethod
                def fresh_variants(song_id, config):
                    return [
                        {"level": "lossless", "ext": "flac", "br": 900_000,
                         "size": 5, "url": "https://new/lossless.flac", "note": "无损 FLAC"},
                        {"level": "standard", "ext": "mp3", "br": 128_000,
                         "size": 5, "url": "https://new/128.mp3", "note": "128k MP3"},
                    ]

            with mock.patch("vidc.core.downloader._stream_to_file", fake_stream), \
                 mock.patch("vidc.core.downloader._music_adapter", return_value=Adapter):
                result = Downloader(cfg)._download_music(
                    task, music, None, lambda *_: None, lambda *_: None
                )

            self.assertEqual(used["url"], "https://new/lossless.flac")
            self.assertEqual(result.path.suffix, ".flac")


class LibraryKindTests(unittest.TestCase):
    def test_media_kind(self):
        from vidc.core.library import media_kind

        self.assertEqual(media_kind("/a/b.flac"), "music")
        self.assertEqual(media_kind("/a/b.MP3"), "music")
        self.assertEqual(media_kind("/a/b.mp4"), "video")

    def test_kind_clause(self):
        from vidc.core.library import _kind_clause

        clause, params = _kind_clause("music")
        self.assertIn("lower(path) LIKE ?", clause)
        self.assertTrue(params and all(p.startswith("%.") for p in params))
        clause, _ = _kind_clause("video")
        self.assertIn("NOT", clause)
        self.assertEqual(_kind_clause(""), ("", []))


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


class NeteaseTests(unittest.TestCase):
    DETAIL = {
        "name": "一程山路",
        "duration": 215800,
        "publishTime": 1582128000000,
        "artists": [{"name": "毛不易"}],
        "album": {"name": "小王", "picUrl": "https://p1.music.126.net/cover.jpg"},
    }
    VARIANTS = [
        {"level": "lossless", "ext": "flac", "br": 803469, "size": 21673663, "url": "https://m7/lossless.flac"},
        {"level": "exhigh", "ext": "mp3", "br": 320000, "size": 8635164, "url": "https://m7/exhigh.mp3"},
        {"level": "higher", "ext": "mp3", "br": 192000, "size": 5181150, "url": "https://m7/higher.mp3"},
        {"level": "standard", "ext": "mp3", "br": 128000, "size": 3454142, "url": "https://m7/standard.mp3"},
    ]

    def test_song_id_from_urls(self):
        from vidc.resolve.adapters.netease import song_id_from_url

        self.assertEqual(song_id_from_url("https://music.163.com/#/song?id=1417849873"), "1417849873")
        self.assertEqual(song_id_from_url("https://music.163.com/song?id=1417849873"), "1417849873")
        self.assertEqual(
            song_id_from_url("https://y.music.163.com/m/song?id=1417849873&userid=1"), "1417849873"
        )
        self.assertIsNone(song_id_from_url("https://music.163.com/#/playlist?id=1234567"))
        self.assertIsNone(song_id_from_url("https://example.com/song?id=1417849873"))

    def test_build_media(self):
        from vidc.resolve.adapters.netease import _build_media

        media = _build_media(
            "https://music.163.com/#/song?id=1417849873", "1417849873",
            self.DETAIL, self.VARIANTS,
        )
        self.assertEqual(media["site"], "NeteaseMusic")
        self.assertEqual(media["title"], "一程山路")
        self.assertEqual(media["uploader"], "毛不易")
        self.assertEqual(media["duration"], 215.8)
        self.assertEqual(media["thumbnail"], "https://p1.music.126.net/cover.jpg")
        self.assertEqual(
            [f["id"] for f in media["formats"]],
            ["lossless", "exhigh", "higher", "standard"],
        )
        self.assertEqual(media["formats"][0]["note"], "无损 FLAC")
        self.assertEqual(media["formats"][1]["note"], "320k MP3")
        music = media["meta"]["music"]
        self.assertEqual(music["provider"], "netease")
        self.assertEqual(music["id"], "1417849873")
        self.assertEqual(music["artists"], "毛不易")
        self.assertEqual(len(music["variants"]), 4)

    def test_lyrics_uses_latest_version_and_falls_back(self):
        from vidc.resolve.adapters import netease

        class Resp:
            def __init__(self, payload):
                self.payload = payload

            def raise_for_status(self):
                pass

            def json(self):
                return self.payload

        calls = []

        class FallbackClient:
            def get(self, url, params=None):
                calls.append(dict(params or {}))
                if (params or {}).get("lv") == -1:
                    return Resp({"lrc": {"lyric": ""}, "tlyric": {"lyric": ""}})
                return Resp({
                    "lrc": {"lyric": "[00:01.00]你好"},
                    "tlyric": {"lyric": "[00:01.00]hello"},
                })

        got = netease._lyrics(FallbackClient(), "3451961424")
        self.assertEqual(calls[0]["lv"], -1)
        self.assertEqual(calls[1]["lv"], 1)
        self.assertEqual(got, {"lrc": "[00:01.00]你好", "translation": "[00:01.00]hello"})

        class LatestClient:
            def get(self, url, params=None):
                calls.append(dict(params or {}))
                return Resp({"lrc": {"lyric": "[00:01.00]latest"}, "tlyric": {"lyric": ""}})

        calls.clear()
        got = netease._lyrics(LatestClient(), "3451961424")
        self.assertEqual(len(calls), 1)
        self.assertEqual(got, {"lrc": "[00:01.00]latest"})

    def test_lyrics_song_id_from_task_meta_or_filename(self):
        from vidc.server.app import _lyrics_song_id

        class DB:
            def __init__(self, row):
                self.row = row

            def query_one(self, sql, params):
                return self.row

        item = {"site": "NeteaseMusic", "task_id": "t1"}
        meta_row = {"meta": '{"music": {"provider": "netease", "id": "3451961424"}}'}
        self.assertEqual(
            _lyrics_song_id(DB(meta_row), item, Path("/x/慌啥子嘛 [3451961424].mp3")),
            "3451961424",
        )
        self.assertEqual(
            _lyrics_song_id(DB(None), item, Path("/x/乌兰巴托的夜 [2080477031].mp3")),
            "2080477031",
        )
        self.assertIsNone(
            _lyrics_song_id(DB(None), {"site": "YouTube"}, Path("/x/clip [123456].mp4"))
        )

    def test_select_music_variant(self):
        self.assertEqual(
            _select_music_variant(self.VARIANTS, "lossless")["level"], "lossless"
        )
        self.assertEqual(
            _select_music_variant(self.VARIANTS, "exhigh")["level"], "exhigh"
        )
        self.assertEqual(
            _select_music_variant(self.VARIANTS, "standard")["level"], "standard"
        )
        for preset in ("best", "1080p", "720p", "audio", ""):
            self.assertEqual(
                _select_music_variant(self.VARIANTS, preset)["level"], "lossless"
            )
        only_mp3 = self.VARIANTS[1:]
        self.assertEqual(_select_music_variant(only_mp3, "lossless")["level"], "exhigh")
        self.assertEqual(_select_music_variant(only_mp3, "higher")["level"], "higher")
        self.assertEqual(
            _select_music_variant(only_mp3[:1], "standard")["level"], "exhigh"
        )
        self.assertIsNone(_select_music_variant([], "best"))


class QQMusicTests(unittest.TestCase):
    DETAIL = {
        "mid": "001HNiTl2PL9SL",
        "title": "卡农",
        "subtitle": "",
        "interval": 228,
        "time_public": "2016-01-07",
        "singer": [{"name": "文武贝"}],
        "album": {
            "name": "文武贝钢琴改编作品集（2016）",
            "title": "文武贝钢琴改编作品集（2016）",
            "mid": "0014RosL0R2M2O",
            "pmid": "0014RosL0R2M2O_3",
            "time_public": "2016-01-07",
        },
        "file": {
            "media_mid": "00069tJw3RnfAa",
            "size_flac": 30_000_000,
            "size_ape": 31_000_000,
            "size_320mp3": 9_138_895,
            "size_192ogg": 4_667_932,
            "size_128mp3": 3_655_689,
            "size_96aac": 2_797_318,
            "size_48aac": 1_392_877,
        },
    }

    @staticmethod
    def _payload(*entries):
        media_mid = QQMusicTests.DETAIL["file"]["media_mid"]
        return {"req_1": {"data": {"midurlinfo": [
            {"filename": f"{prefix}{media_mid}.{ext}", "purl": purl}
            for prefix, ext, purl in entries
        ]}}}

    def test_song_mid_from_urls(self):
        from vidc.resolve.adapters.qqmusic import matches_url, song_mid_from_url

        for url in (
            "https://y.qq.com/n/ryqq_v2/songDetail/001HNiTl2PL9SL",
            "https://y.qq.com/n/ryqq/songDetail/001HNiTl2PL9SL",
            "https://y.qq.com/n/yqq/song/001HNiTl2PL9SL.html",
            "https://i.y.qq.com/v8/playsong.html?songmid=001HNiTl2PL9SL",
        ):
            self.assertEqual(song_mid_from_url(url), "001HNiTl2PL9SL", url)
            self.assertTrue(matches_url(url), url)
        self.assertIsNone(song_mid_from_url("https://y.qq.com/n/ryqq/playlist/123456"))
        self.assertIsNone(song_mid_from_url("https://y.qq.com/n/ryqq_v2/player"))
        self.assertFalse(matches_url("https://example.com/n/ryqq/songDetail/001HNiTl2PL9SL"))

    def test_variants_keep_playable_levels(self):
        from vidc.resolve.adapters.qqmusic import _variants_from

        payload = self._payload(
            ("F000", "flac", "F000xxx.flac?vkey=1"),
            ("A000", "ape", "A000xxx.ape?vkey=1"),
            ("M800", "mp3", "M800xxx.mp3?vkey=1"),
            ("O600", "ogg", "O600xxx.ogg?vkey=1"),
            ("M500", "mp3", "M500xxx.mp3?vkey=1"),
            ("C400", "m4a", "C400xxx.m4a?vkey=1"),
        )
        variants = _variants_from(payload, self.DETAIL)
        self.assertEqual(
            [item["level"] for item in variants],
            ["lossless", "exhigh", "higher", "standard"],
        )
        self.assertEqual(
            [item["ext"] for item in variants], ["flac", "mp3", "ogg", "mp3"]
        )
        self.assertEqual(variants[1]["br"], 320_000)
        self.assertEqual(variants[2]["br"], 192_000)
        self.assertEqual(variants[3]["br"], 128_000)
        self.assertEqual(variants[0]["note"], "无损 FLAC")
        self.assertEqual(variants[2]["note"], "192k OGG")
        self.assertTrue(variants[0]["url"].startswith("https://dl.stream.qqmusic.qq.com/"))

    def test_variants_aac_is_only_a_fallback(self):
        from vidc.resolve.adapters.qqmusic import _variants_from

        variants = _variants_from(self._payload(
            ("M500", "mp3", "M500xxx.mp3?vkey=1"),
            ("C400", "m4a", "C400xxx.m4a?vkey=1"),
        ), self.DETAIL)
        self.assertEqual(len(variants), 1)
        self.assertEqual(variants[0]["ext"], "mp3")

        only_aac = _variants_from(
            self._payload(("C400", "m4a", "C400xxx.m4a?vkey=1")), self.DETAIL
        )
        self.assertEqual(len(only_aac), 1)
        self.assertEqual(only_aac[0]["level"], "standard")
        self.assertEqual(only_aac[0]["note"], "96k AAC")

        # 192k OGG is a real quality level, so it does not fall back to AAC.
        ogg_only = _variants_from(self._payload(
            ("O600", "ogg", "O600xxx.ogg?vkey=1"),
            ("C400", "m4a", "C400xxx.m4a?vkey=1"),
        ), self.DETAIL)
        self.assertEqual([item["level"] for item in ogg_only], ["higher"])
        self.assertEqual(ogg_only[0]["ext"], "ogg")

    def test_variants_skip_unplayable_streams(self):
        from vidc.resolve.adapters.qqmusic import _variants_from

        self.assertEqual(_variants_from(self._payload(
            ("F000", "flac", ""), ("M800", "mp3", ""), ("M500", "mp3", ""),
        ), self.DETAIL), [])

    def test_build_media(self):
        from vidc.resolve.adapters.qqmusic import _build_media

        variants = [
            {"level": "exhigh", "ext": "mp3", "br": 320_000, "size": 9_138_895,
             "url": "https://dl/x.mp3", "note": "320k MP3"},
            {"level": "standard", "ext": "mp3", "br": 128_000, "size": 3_655_689,
             "url": "https://dl/x128.mp3", "note": "128k MP3"},
        ]
        lyrics = {"lrc": "[00:01.00]你好", "translation": "[00:01.00]hello"}
        media = _build_media(
            "https://y.qq.com/n/ryqq_v2/songDetail/001HNiTl2PL9SL",
            "001HNiTl2PL9SL", self.DETAIL, variants, lyrics,
        )
        self.assertEqual(media["site"], "QQMusic")
        self.assertEqual(media["title"], "卡农")
        self.assertEqual(media["uploader"], "文武贝")
        self.assertEqual(media["duration"], 228.0)
        self.assertEqual(media["thumbnail"], "https://y.qq.com/music/photo_new/T002R300x300M0000014RosL0R2M2O_3.jpg")
        self.assertEqual([f["id"] for f in media["formats"]], ["exhigh", "standard"])
        music = media["meta"]["music"]
        self.assertEqual(music["provider"], "qqmusic")
        self.assertEqual(music["id"], "001HNiTl2PL9SL")
        self.assertEqual(music["upload_date"], "20160107")
        self.assertEqual(music["album"], "文武贝钢琴改编作品集（2016）")
        self.assertEqual(music["lyrics"], lyrics)
        self.assertEqual(len(music["variants"]), 2)

    def test_lyrics_decode_and_validation(self):
        import base64

        from vidc.resolve.adapters.qqmusic import _lyrics_from

        def b64(text):
            return base64.b64encode(text.encode("utf-8")).decode()

        payload = {"req_2": {"code": 0, "data": {
            "lyric": b64("[00:01.00]你好\n[00:02.00]世界"),
            "trans": b64("[00:01.00]hello\n[00:02.00]world"),
        }}}
        self.assertEqual(_lyrics_from(payload), {
            "lrc": "[00:01.00]你好\n[00:02.00]世界",
            "translation": "[00:01.00]hello\n[00:02.00]world",
        })
        self.assertEqual(_lyrics_from({"req_2": {"code": 0, "data": {
            "lyric": b64("plain text, no timestamps"),
        }}}), {})
        self.assertEqual(_lyrics_from({"req_2": {"code": 1}}), {})

    def test_lyrics_ref_from_task_meta_or_filename(self):
        from vidc.server.app import _music_ref

        class DB:
            def __init__(self, row):
                self.row = row

            def query_one(self, sql, params):
                return self.row

        item = {"site": "QQMusic", "task_id": "t1"}
        meta_row = {"meta": '{"music": {"provider": "qqmusic", "id": "001HNiTl2PL9SL"}}'}
        self.assertEqual(
            _music_ref(DB(meta_row), item, Path("/x/卡农 [001HNiTl2PL9SL].mp3")),
            {"provider": "qqmusic", "id": "001HNiTl2PL9SL"},
        )
        self.assertEqual(
            _music_ref(DB(None), item, Path("/x/卡农 [001HNiTl2PL9SL].mp3")),
            {"provider": "qqmusic", "id": "001HNiTl2PL9SL"},
        )
        self.assertIsNone(
            _music_ref(DB(None), {"site": "YouTube"}, Path("/x/clip [123456].mp4"))
        )

    def test_cookie_header_and_uin(self):
        from vidc.core.cookies import CookieStore
        from vidc.resolve.adapters.qqmusic import _cookie

        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config(Path(tmp) / "config.toml")
            cfg.set("cookies.dir", tmp)
            path = CookieStore(cfg).path_for("qqmusic")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                "# Netscape HTTP Cookie File\n"
                ".y.qq.com\tTRUE\t/\tFALSE\t0\tuin\to123456789\n"
                ".y.qq.com\tTRUE\t/\tFALSE\t0\tqqmusic_key\tsecret\n",
                encoding="utf-8",
            )
            header, uin = _cookie(cfg)
            self.assertIn("uin=o123456789", header)
            self.assertIn("qqmusic_key=secret", header)
            self.assertEqual(uin, "123456789")


class TaskKindTests(unittest.TestCase):
    def test_public_task_kind(self):
        from vidc.core.tasks import public_task

        video = public_task({
            "id": "1", "status": "COMPLETED", "format_selector": "1080p",
            "audio_only": 0, "subs": "[]", "meta": '{"http_headers": {}}',
        })
        self.assertEqual(video["kind"], "video")
        self.assertEqual(video["meta"], {"webpage_url": ""})

        music = public_task({
            "id": "2", "status": "COMPLETED", "format_selector": "exhigh",
            "audio_only": 0, "subs": "[]",
            "meta": '{"music": {"provider": "netease", "id": "1"}}',
        })
        self.assertEqual(music["kind"], "music")

        audio_only = public_task({
            "id": "3", "status": "QUEUED", "format_selector": "audio",
            "audio_only": 1, "subs": "[]", "meta": "{}",
        })
        self.assertEqual(audio_only["kind"], "music")

        legacy_music = public_task({
            "id": "4", "status": "COMPLETED", "format_selector": "lossless",
            "audio_only": 0, "subs": "[]", "meta": "{}",
        })
        self.assertEqual(legacy_music["kind"], "music")

    def test_public_tasks_attach_media_id(self):
        from vidc.core.tasks import public_tasks

        class DB:
            def query(self, sql, params=()):
                return [
                    {"id": 11, "task_id": "t1", "path": "/x/a.mp4"},
                    {"id": 12, "task_id": "t2", "path": "/x/b.mp3"},
                ]

        tasks = [
            {"id": "t1", "status": "COMPLETED", "output_path": "/x/a.mp4", "subs": "[]", "meta": "{}"},
            {"id": "t2", "status": "COMPLETED", "output_path": "/x/moved.mp3", "subs": "[]", "meta": "{}"},
            {"id": "t3", "status": "FAILED", "output_path": "", "subs": "[]", "meta": "{}"},
        ]
        pubs = public_tasks(DB(), tasks)
        self.assertEqual([p["media_id"] for p in pubs], [11, 12, 0])


if __name__ == "__main__":
    unittest.main()
