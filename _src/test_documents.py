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


PDF = "application/pdf"
OLD = {"obj": "Hennessy", "parent": "P", "name": "Payment Schedule.pdf", "mime": PDF}


def f(fid, name, parent="P", mime=PDF):
    return {"id": fid, "name": name, "parentId": parent, "mimeType": mime, "objectFolder": "Hennessy"}


class Replacement(unittest.TestCase):
    def find(self, items, used=()):
        import sync
        return sync.find_replacement(OLD, items, set(used))

    def test_renamed_file_with_one_candidate_is_replaced(self):
        new = f("new", "Payment option.pdf")
        other = f("x", "Brochure.pdf", parent="Q")  # другая папка
        used = f("u", "Brochure.pdf")               # уже на сайте
        self.assertEqual(self.find([new, other, used], used={"u"}), new)

    def test_two_candidates_are_not_replaced(self):
        self.assertIsNone(self.find([f("a", "Payment option.pdf"), f("b", "Price list.pdf")]))

    def test_same_name_still_wins(self):
        same = f("s", "payment  schedule.pdf")
        self.assertEqual(self.find([same, f("b", "Other.pdf")]), same)


class MissingIssue(unittest.TestCase):
    LOST = [("hennessy-residence", "payment", "1IV10aD")]

    def run_sync(self, existing, lost):
        import json, sync
        calls = []

        def fake(cmd, **kw):
            calls.append(cmd[1:3])
            out = json.dumps(existing) if cmd[1:3] == ["issue", "list"] else ""
            return type("R", (), {"stdout": out})()
        with patch.dict("os.environ", {"GH_TOKEN": "t"}), patch("sync.subprocess.run", fake):
            sync.sync_issue(lost)
        return calls

    def test_created_when_missing(self):
        self.assertEqual(self.run_sync([], self.LOST), [["issue", "list"], ["issue", "create"]])

    def test_updated_only_when_list_changed(self):
        import sync
        body = "Файлы пропали с диска, замену синк не нашёл. Поправьте ссылку в `_src/data.json` вручную.\n\n- `hennessy-residence` · `payment` · старый id `1IV10aD`\n"
        issue = {"number": 7, "title": sync.ISSUE_TITLE, "body": body}
        self.assertEqual(self.run_sync([issue], self.LOST), [["issue", "list"]])
        self.assertEqual(self.run_sync([issue], self.LOST + [("a", "b", "c")]), [["issue", "list"], ["issue", "edit"]])

    def test_closed_when_list_is_empty(self):
        import sync
        issue = {"number": 7, "title": sync.ISSUE_TITLE, "body": "x"}
        self.assertEqual(self.run_sync([issue], []), [["issue", "list"], ["issue", "close"]])
        self.assertEqual(self.run_sync([], []), [["issue", "list"]])
