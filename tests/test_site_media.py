import struct
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from zipfile import ZipFile

ASSETS = Path(__file__).resolve().parents[1] / "docs" / "assets"


class SiteMediaTests(unittest.TestCase):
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
            for shot in ("orbit", "landing", "visor", "coast", "dawn"):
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
