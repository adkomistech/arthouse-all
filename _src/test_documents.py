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


class RenamedRows(unittest.TestCase):
    def test_same_name_replacement_is_not_listed(self):
        import sync
        paths = {"o1": {"name": "Payment Schedule.pdf"}, "o2": {"name": "Price.pdf"}}
        mapping = {"o1": f("n1", "Payment option.pdf"), "o2": f("n2", "price.pdf")}
        where = {"o1": ("s", "payment"), "o2": ("s", "price")}
        self.assertEqual(sync.renamed_rows(mapping, where, paths),
                         [("s", "payment", "Payment Schedule.pdf", "Payment option.pdf", "n1")])


class MissingIssue(unittest.TestCase):
    LOST = [("hennessy-residence", "payment", "1IV10aD")]
    REN = [("hennessy-residence", "payment", "Payment Schedule.pdf", "Payment option.pdf", "1mhMmFYM")]

    def run_sync(self, existing, lost, renamed=()):
        import json, sync
        calls = []

        def fake(cmd, **kw):
            calls.append(cmd[1:3])
            if cmd[1:3] == ["issue", "list"]:
                return type("R", (), {"stdout": json.dumps(existing)})()
            calls[-1] = cmd[1:3] + [cmd[cmd.index("--body") + 1]] if "--body" in cmd else cmd[1:3]
            return type("R", (), {"stdout": ""})()
        with patch.dict("os.environ", {"GH_TOKEN": "t"}), patch("sync.subprocess.run", fake):
            sync.sync_issue(lost, renamed)
        return calls

    def issue(self, body):
        import sync
        return {"number": 7, "title": sync.ISSUE_TITLE, "body": body}

    def test_created_when_missing(self):
        calls = self.run_sync([], self.LOST)
        self.assertEqual([c[:2] for c in calls], [["issue", "list"], ["issue", "create"]])
        self.assertIn("1IV10aD", calls[1][2])

    def test_updated_only_when_list_changed(self):
        body = self.run_sync([], self.LOST)[1][2]
        self.assertEqual(len(self.run_sync([self.issue(body)], self.LOST)), 1)
        self.assertEqual([c[:2] for c in self.run_sync([self.issue(body)], self.LOST + [("a", "b", "c")])][1:], [["issue", "edit"]])

    def test_renamed_replacement_is_listed_and_accumulates(self):
        body = self.run_sync([], [], self.REN)[1][2]
        self.assertIn("Payment Schedule.pdf → Payment option.pdf", body)
        more = [("a", "b", "x.pdf", "y.pdf", "id2")]
        edited = self.run_sync([self.issue(body)], [], more)[1][2]   # в этом прогоне старой замены уже нет
        self.assertIn("Payment option.pdf", edited)
        self.assertIn("y.pdf", edited)

    def test_closed_only_when_nothing_is_left(self):
        lost_body = self.run_sync([], self.LOST)[1][2]
        self.assertEqual([c[:2] for c in self.run_sync([self.issue(lost_body)], [])][1:], [["issue", "close"]])
        ren_body = self.run_sync([], [], self.REN)[1][2]
        self.assertEqual(len(self.run_sync([self.issue(ren_body)], [])), 1)   # замены ждут человека
        self.assertEqual(len(self.run_sync([], [])), 1)
