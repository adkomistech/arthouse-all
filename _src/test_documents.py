import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import build


class Documents(unittest.TestCase):
    def test_replacing_drive_file_preserves_public_url(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(build, "SITE", Path(tmp)):
            project = dict(build.DATA["projects"][0], items=[{"k": "priceA", "t": "pdf", "id": {"ru": "first", "en": "english"}}])
            for fid in ("first", "second"):
                project["items"][0]["id"]["ru"] = fid
                build.build_project("ru", project)
                page = Path(tmp, "ru", project["slug"])
                self.assertIn('href="priceA/"', (page / "index.html").read_text())
                redirect = (page / "priceA/index.html").read_text()
                self.assertIn(f"https://drive.google.com/file/d/{fid}/view", redirect)
                self.assertNotIn("english", redirect)

    def test_sign_in_page_is_not_a_public_document(self):
        import sync
        with patch("sync.urllib.request.urlopen") as get:
            response = get.return_value.__enter__.return_value
            response.status = 200
            response.read.return_value = b"_DRIVE_VIEWER"
            response.url = "https://accounts.google.com/signin"
            with self.assertRaises(ValueError):
                sync.check_document("sample")
            response.url = "https://drive.google.com/file/d/sample/view"
            sync.check_document("sample")
            response.read.return_value = b"Request access"
            with self.assertRaises(ValueError):
                sync.check_document("sample")
