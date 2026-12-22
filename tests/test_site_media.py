import struct
import unittest
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from shotcut_mcp.platform import shotcut_file_hash

ASSETS = Path(__file__).resolve().parents[1] / "docs" / "assets"
PHOTOS = {
    "launch": "s69-39525",
    "eagle": "as11-40-5948",
    "visor": "as11-40-5903",
    "footprint": "as11-40-5878",
    "earthrise": "as11-44-6550",
}


def jpeg_size(data: bytes) -> tuple[int, int]:
    height, width = struct.unpack_from(">HH", data, data.index(b"\xff\xc0") + 5)
    return width, height


class SiteMediaTests(unittest.TestCase):
    def test_shared_links_use_the_same_public_preview_image(self) -> None:
        tags = {}

        def record(tag: str, attrs: list[tuple[str, str | None]]) -> None:
            if tag == "meta":
                meta = dict(attrs)
                tags[meta.get("property") or meta.get("name")] = meta.get("content")

        parser = HTMLParser()
        with patch.object(parser, "handle_starttag", record):
            parser.feed((ASSETS.parent / "index.html").read_text(encoding="utf-8"))
        self.assertEqual(tags["twitter:card"], "summary_large_image")
        self.assertEqual(tags["twitter:image"], tags["og:image"])
        self.assertEqual(tags["twitter:image:alt"], tags["og:image:alt"])
        self.assertTrue(tags["og:image:alt"])
        base = "https://matrodrigs.github.io/shotcut-mcp/assets/"
        self.assertTrue(tags["og:image"].startswith(base))
        jpeg = (ASSETS / tags["og:image"].removeprefix(base)).read_bytes()
        self.assertEqual(
            jpeg_size(jpeg),
            (int(tags["og:image:width"]), int(tags["og:image:height"])),
        )

    def test_parallax_download_contains_the_editable_timeline_and_its_media(
        self,
    ) -> None:
        with ZipFile(ASSETS / "parallax.zip") as bundle:
            credits = bundle.read("credits.txt").decode("utf-8")
            self.assertIn("Aphelion", credits)
            self.assertIn("Scott Buckley", credits)
            self.assertIn("https://creativecommons.org/licenses/by/4.0/", credits)
            project = ET.fromstring(bundle.read("parallax.mlt"))
            self.assertNotIn("root", project.attrib)
            profile = project.find("profile")
            self.assertIsNotNone(profile)
            self.assertEqual(
                tuple(
                    int(profile.get(key))
                    for key in ("width", "height", "frame_rate_num", "frame_rate_den")
                ),
                (1920, 1080, 24, 1),
            )
            files = {
                producer.get("id"): producer.findtext("property[@name='resource']")
                for producer in project.findall("producer")
                if producer.findtext("property[@name='mlt_service']") != "color"
            }
            for name in files.values():
                with self.subTest(resource=name):
                    self.assertNotRegex(name, r"[/\\:]")
                    self.assertGreater(bundle.getinfo(name).file_size, 0)
            tracks = {
                track.findtext("property[@name='shotcut:name']"): [
                    files[entry.get("producer")]
                    for entry in track.findall("entry")
                    if entry.get("producer") in files
                ]
                for track in project.findall("playlist")
            }
            self.assertEqual(len(tracks["Worlds"]), 8)
            self.assertEqual(tracks["Titles"], ["title.png", "credits.png"])
            self.assertEqual(tracks["Score"], ["music.flac"])
            self.assertEqual(tracks["Sound design"], ["sound.flac"])
            markers = project.findall(
                ".//properties[@name='shotcut:markers']/properties"
            )
            self.assertEqual(len(markers), 9)
            self.assertEqual(
                markers[-1].findtext("property[@name='end']"), "00:00:36.000"
            )

    def test_download_includes_the_twelve_second_teaser_and_its_audio(self) -> None:
        with ZipFile(ASSETS / "parallax.zip") as bundle:
            teaser = ET.fromstring(bundle.read("result/teaser.mlt"))
            self.assertNotIn("root", teaser.attrib)
            self.assertEqual(teaser.find("profile").get("frame_rate_num"), "24")
            self.assertEqual(teaser.find("tractor").get("out"), "287")
            sources = {
                producer.get("id"): producer.findtext("property[@name='resource']")
                for producer in teaser.findall("producer")
                if producer.findtext("property[@name='mlt_service']") != "color"
            }
            clips = [
                (sources[entry.get("producer")], entry.get("in"), entry.get("out"))
                for entry in teaser.findall("playlist/entry")
                if entry.get("producer") in sources
            ]
            self.assertEqual(
                clips,
                [
                    ("../01-eclipse.mp4", "0", "95"),
                    ("../03-gate.mp4", "0", "95"),
                    ("../05-pulse.mp4", "0", "95"),
                    ("bed.flac", "0", "287"),
                    ("effects.flac", "0", "287"),
                ],
            )
            for name in sources.values():
                path = name[3:] if name.startswith("../") else f"result/{name}"
                self.assertGreater(bundle.getinfo(path).file_size, 0)
            self.assertIn(b"Aphelion", bundle.read("result/credits.txt"))

    def test_prompt_examples_start_collapsed(self) -> None:
        examples = []

        def record(tag: str, attrs: list[tuple[str, str | None]]) -> None:
            if tag == "details" and dict(attrs).get("name") == "examples":
                examples.append(dict(attrs))

        parser = HTMLParser()
        with patch.object(parser, "handle_starttag", record):
            parser.feed((ASSETS.parent / "index.html").read_text(encoding="utf-8"))
        self.assertTrue(examples)
        for example in examples:
            self.assertNotIn("open", example)

    def test_first_light_score_matches_the_editable_project(self) -> None:
        score = ASSETS / "score.mp3"
        with ZipFile(ASSETS / "first-light.zip") as bundle:
            self.assertEqual(bundle.read(score.name), score.read_bytes())
            project = ET.fromstring(bundle.read("first-light.mlt"))
            producer = next(
                p
                for p in project.findall("producer")
                if p.findtext("property[@name='resource']") == score.name
            )
            self.assertEqual(
                producer.findtext("property[@name='shotcut:hash']"),
                shotcut_file_hash(score),
            )
            self.assertIn(b"Capacete", bundle.read("credits.txt"))

    def test_first_light_uses_full_size_stills_on_the_site_and_in_shotcut(self) -> None:
        with ZipFile(ASSETS / "first-light.zip") as bundle:
            project = ET.fromstring(bundle.read("first-light.mlt"))
            profile = project.find("profile")
            self.assertIsNotNone(profile)
            size = int(profile.attrib["width"]), int(profile.attrib["height"])
            self.assertEqual(size, (1920, 816))
            resources = {
                p.text for p in project.findall(".//property[@name='resource']")
            }
            for shot in PHOTOS:
                with self.subTest(shot=shot):
                    self.assertIn(f"{shot}.jpg", resources)
                    self.assertEqual(jpeg_size(bundle.read(f"{shot}.jpg")), size)

                    webp = (ASSETS / f"{shot}.webp").read_bytes()
                    self.assertEqual(webp[8:16], b"WEBPVP8 ")
                    key_frame = webp.index(b"\x9d\x01\x2a")
                    self.assertEqual(
                        struct.unpack_from("<HH", webp, key_frame + 3), size
                    )

    def test_first_light_photo_credits_match_the_download(self) -> None:
        photos = {}

        def record(tag: str, attrs: list[tuple[str, str | None]]) -> None:
            image = dict(attrs)
            if tag == "img" and "data-photo" in image:
                photos[image["src"]] = image["data-photo"]

        parser = HTMLParser()
        with patch.object(parser, "handle_starttag", record):
            parser.feed((ASSETS.parent / "index.html").read_text(encoding="utf-8"))
        with ZipFile(ASSETS / "first-light.zip") as bundle:
            credits = " ".join(bundle.read("credits.txt").decode("utf-8").split())
        for shot, photo in PHOTOS.items():
            with self.subTest(shot=shot):
                self.assertEqual(photos[f"./assets/{shot}.webp"], photo)
                self.assertIn(f"{shot}.jpg NASA {photo.upper()}", credits)
                self.assertIn(
                    f"https://images-assets.nasa.gov/image/{photo}/{photo}~orig.jpg",
                    credits,
                )
