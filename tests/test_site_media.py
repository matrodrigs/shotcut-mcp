import struct
import unittest
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

ASSETS = Path(__file__).resolve().parents[1] / "docs" / "assets"
PHOTOS = {
    "launch": "s69-39525",
    "eagle": "as11-40-5948",
    "visor": "as11-40-5903",
    "footprint": "as11-40-5878",
    "earthrise": "as11-44-6550",
}


class SiteMediaTests(unittest.TestCase):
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
            self.assertIn("score.mp3", resources)
            self.assertEqual(
                bundle.read("score.mp3"), (ASSETS / "score.mp3").read_bytes()
            )
            for shot in PHOTOS:
                with self.subTest(shot=shot):
                    self.assertIn(f"{shot}.jpg", resources)
                    jpeg = bundle.read(f"{shot}.jpg")
                    start_of_frame = jpeg.index(b"\xff\xc0")
                    height, width = struct.unpack_from(">HH", jpeg, start_of_frame + 5)
                    self.assertEqual((width, height), size)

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
