"""End-to-end sync and parse tests against a fake Canvas server.

    python -m unittest discover tests
"""

import json
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

import pymupdf

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from canvaspanda import api, db, parse, sync, tools


def ago(days):
    return (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


def pdf(text):
    doc = pymupdf.open()
    page = doc.new_page()
    if text:
        page.insert_text((72, 72), text)
    return doc.tobytes()


class SyncTest(unittest.TestCase):
    def setUp(self):
        test = self
        self.hits, self.auth, self.fail = [], {}, {}

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                url = urlsplit(self.path)
                test.hits.append(url.path)
                test.auth[url.path] = self.headers.get("Authorization")
                status, body, headers = 200, b"", {}
                if test.fail.get(url.path):
                    status, body = test.fail[url.path].pop(0)
                elif url.path in test.blobs:
                    body = test.blobs[url.path]
                elif url.path in test.pages:
                    data = test.pages[url.path]
                    if isinstance(data, list):  # one item per page
                        n = int(parse_qs(url.query).get("page", ["1"])[0])
                        if n < len(data):
                            headers["Link"] = f'<{test.base}{url.path}?page={n + 1}>; rel="next"'
                        data = data[n - 1:n]
                    body = json.dumps(data).encode()
                else:
                    status = 404
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.base = f"http://127.0.0.1:{server.server_port}"

        def file(fid, name, ctype="application/pdf"):
            return {"id": fid, "display_name": name, "content-type": ctype, "size": 10,
                    "updated_at": ago(5), "url": f"{self.base}/files/{fid}/download?verifier=x"}

        self.linked = file(50, "worksheet.pdf")
        self.essay = {
            "id": 10, "name": "Essay", "created_at": ago(9), "updated_at": ago(9),
            "due_at": ago(-3), "submission": {"workflow_state": "unsubmitted"},
            "description": '<p>Write&nbsp;it.</p><a href="/courses/1/files/50/download">ws</a>'
                           '<a href="https://docs.example.com/d">doc</a><script>x()</script>',
        }
        self.old = {"id": 11, "name": "Ancient", "created_at": ago(300),
                    "updated_at": ago(300), "due_at": ago(290), "description": None}
        self.undated = {"id": 12, "name": "Undated", "created_at": ago(300),
                        "updated_at": ago(300), "due_at": None, "description": ""}
        self.news = {"id": 10, "title": "Week 1", "message": "<p>Read this</p>",
                     "posted_at": ago(2), "attachments": [file(51, "hw.pdf"),
                                                          file(52, "x.docx", "application/msword")]}
        self.pages = {
            "/api/v1/courses": [{"id": 1, "name": "AP US History", "course_code": "HIST-1"},
                                {"id": 2, "access_restricted_by_date": True}],
            "/api/v1/courses/1/assignments": [self.essay, self.old, self.undated],
            "/api/v1/courses/1/discussion_topics": [self.news],
            "/api/v1/files/50": self.linked,
        }
        self.blobs = {"/files/50/download": pdf("Linked worksheet"),
                      "/files/51/download": pdf("Problems 1-20")}
        self.client = api.CanvasClient(self.base, "tok")
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patcher = mock.patch.object(db, "DATA_DIR", Path(folder.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.conn = db.connect_sync()
        self.addCleanup(self.conn.close)
        self.parsed = db.connect_parsed()
        self.addCleanup(self.parsed.close)
        patcher = mock.patch("canvaspanda.api.time.sleep")
        self.sleep = patcher.start()
        self.addCleanup(patcher.stop)

    def sync(self):
        self.hits.clear()
        log = sync.run_sync(self.conn, self.client, 60)
        self.parse_log = parse.run_parse(self.conn, self.parsed)
        return log

    def row(self, item_id):
        table = db.TABLES[item_id.split("_")[0]]
        return self.parsed.execute(f"SELECT * FROM {table} WHERE id = ?", (item_id,)).fetchone()

    def test_first_sync_then_no_op(self):
        log = self.sync()
        self.assertEqual(log["errors"], [])
        self.assertEqual({e["id"] for e in log["added"]},
                         {"assignment_10", "assignment_12", "announcement_10"})
        self.assertEqual(self.row("assignment_10")["body_text"],
                         "Write it.\nwsdoc (https://docs.example.com/d)")
        self.assertEqual(db.get_attachments(self.parsed, "assignment_10")[50]["extracted_text"],
                         "Linked worksheet")
        files = db.get_attachments(self.parsed, "announcement_10")
        self.assertEqual((files[51]["extracted_text"], files[52]["status"]),
                         ("Problems 1-20", "unsupported"))

        self.assertEqual(sorted(self.parse_log["parsed"]), ["hw.pdf", "worksheet.pdf"])
        self.assertEqual(db.resolve_course(self.parsed, "apush"), 1)

        log = self.sync()
        self.assertEqual((self.parse_log["parsed"], self.parse_log["already_parsed_count"]), ([], 2))
        self.assertEqual((log["added"], log["updated"], log["removed"], log["unchanged_count"]),
                         ([], [], [], 3))
        self.assertFalse([h for h in self.hits if h.endswith("/download")])

    def test_edits_keep_flags(self):
        self.sync()
        with self.parsed:
            db.update_flags(self.parsed, "assignment_10", {"tags": ["big"], "note": "ask"})
        self.essay.update(description="<p>New</p>", updated_at=ago(0))
        self.news["message"] = "<p>Changed</p>"
        log = self.sync()
        self.assertEqual({e["id"]: e["changes"] for e in log["updated"]},
                         {"assignment_10": ["text", "attachments"], "announcement_10": ["text"]})
        self.assertEqual(db.get_flags(self.parsed, "assignment_10"),
                         {"done": False, "priority": None, "tags": ["big"], "note": "ask"})

    def test_submission_sets_done_once(self):
        self.sync()
        with self.parsed:
            db.update_flags(self.parsed, "assignment_10", {"tags": ["big"]})
        self.essay["submission"] = {"workflow_state": "submitted", "submitted_at": ago(0)}
        self.assertEqual(self.sync()["updated"][0]["changes"], ["submission"])
        flags = db.get_flags(self.parsed, "assignment_10")
        self.assertEqual((flags["done"], flags["tags"]), (True, ["big"]))

        with self.parsed:
            db.update_flags(self.parsed, "assignment_10", {"done": False})
        self.essay["submission"].update(workflow_state="graded", score=9)
        self.sync()
        self.assertFalse(db.get_flags(self.parsed, "assignment_10")["done"])

    def test_done_items_keep_their_files(self):
        self.sync()
        with self.parsed:
            db.update_flags(self.parsed, "assignment_10", {"done": True, "note": "part 1"})
        self.linked["updated_at"] = ago(0)
        self.blobs["/files/50/download"] = pdf("New version")
        self.essay["due_at"] = ago(-9)
        self.assertEqual(self.sync()["updated"][0]["changes"], ["due_at"])
        self.assertFalse([h for h in self.hits if "/files/50" in h])
        self.assertEqual(self.parse_log["parsed"], [])
        self.assertEqual(db.get_attachments(self.parsed, "assignment_10")[50]["extracted_text"],
                         "Linked worksheet")
        with self.parsed:  # reopening it catches up
            db.update_flags(self.parsed, "assignment_10", {"done": False})
        self.sync()
        self.assertEqual(self.parse_log["parsed"], ["worksheet.pdf"])
        self.assertEqual(db.get_flags(self.parsed, "assignment_10")["note"], "part 1")

    def test_everything_is_compared_before_anything_is_parsed(self):
        self.sync()
        self.linked["updated_at"] = ago(0)
        self.blobs["/files/50/download"] = pdf("New version")
        self.hits.clear()
        with mock.patch("canvaspanda.parse.parse_pdf") as parse_pdf:
            log = sync.run_sync(self.conn, self.client, 60)
            parse_pdf.assert_not_called()
        self.assertEqual([e["id"] for e in log["updated"]], ["assignment_10"])
        self.assertEqual([h for h in self.hits if h.endswith("/download")], ["/files/50/download"])
        with mock.patch("canvaspanda.parse.parse_pdf", wraps=parse.parse_pdf) as parse_pdf:
            parse.run_parse(self.conn, self.parsed)
            self.assertEqual(parse_pdf.call_count, 1)

    def test_replaced_pdf(self):
        self.sync()
        # Re-uploaded but identical: downloaded, not re-parsed, not reported.
        self.linked["updated_at"] = ago(1)
        with mock.patch("canvaspanda.parse.parse_pdf") as parse_pdf:
            self.assertEqual(self.sync()["updated"], [])
            parse_pdf.assert_not_called()
        self.assertIn("/files/50/download", self.hits)
        # Really different, and scanned.
        self.linked["updated_at"] = ago(0)
        self.blobs["/files/50/download"] = pdf("")
        self.assertEqual(self.sync()["updated"][0]["changes"], ["attachments"])
        self.assertEqual(db.get_attachments(self.parsed, "assignment_10")[50]["status"], "needs_ocr")
        self.assertEqual(self.parse_log["needs_ocr"], ["worksheet.pdf"])
        # The replaced file's bytes are gone from sync.db.
        self.assertEqual(self.conn.execute("SELECT count(*) FROM files").fetchone()[0], 2)

    def test_bad_files_do_not_stop_sync(self):
        del self.pages["/api/v1/files/50"]
        self.blobs["/files/51/download"] = b"not a pdf"
        log = self.sync()
        self.assertEqual((len(log["added"]), len(log["errors"])), (3, 1))
        self.assertEqual(db.get_attachments(self.parsed, "announcement_10")[51]["status"], "parse_error")
        self.pages["/api/v1/files/50"] = self.linked  # recovers next time
        self.assertEqual(self.sync()["updated"][0]["changes"], ["attachments"])
        del self.pages["/api/v1/files/50"]  # and later failure keeps the text
        self.assertEqual(self.sync()["updated"], [])
        self.assertEqual(db.get_attachments(self.parsed, "assignment_10")[50]["status"], "parsed")

    def test_removed_and_restored(self):
        self.sync()
        path = "/api/v1/courses/1/assignments"
        self.fail[path] = [(403, b"no")]  # a failed listing must not look like removal
        log = self.sync()
        self.assertEqual((log["removed"], len(log["errors"])), ([], 1))
        full = self.pages[path]
        self.pages[path] = [self.old, self.undated]
        self.assertEqual([e["id"] for e in self.sync()["removed"]], ["assignment_10"])
        self.assertEqual(self.sync()["removed"], [])
        self.pages[path] = full
        self.assertEqual(self.sync()["updated"][0]["changes"], ["restored"])
        self.assertIsNone(self.row("assignment_10")["removed_at"])

    def test_rate_limit_retry(self):
        self.fail["/api/v1/courses"] = [(403, b"403 Forbidden (Rate Limit Exceeded)"), (502, b"")]
        self.assertEqual(self.sync()["errors"], [])
        self.assertEqual(self.sleep.call_count, 2)

    def test_token_stays_on_canvas(self):
        other = self.base.replace("127.0.0.1", "localhost")
        self.client.download(f"{other}/files/51/download")
        self.assertIsNone(self.auth["/files/51/download"])
        self.client.download(f"{self.base}/files/51/download")
        self.assertEqual(self.auth["/files/51/download"], "Bearer tok")

    def test_tools(self):
        self.sync()
        kw = {"client": self.client, "conn": self.conn}
        for name in ("apush", "HIST-1", "history", "US Hist", 1, "1"):
            self.assertEqual(len(tools.get_announcements(name, **kw)), 1, name)
        self.assertEqual(tools.get_announcements("apush", ago(1), **kw), [])
        self.assertEqual({i["name"] for i in tools.get_assignments("apush", ago(60), **kw)},
                         {"Essay", "Undated"})
        self.assertEqual([i["id"] for i in tools.get_assignment("apush", "essay", **kw)],
                         ["assignment_10"])
        self.assertEqual(len(tools.get_announcement("apush", "week", **kw)), 1)
        with self.assertRaises(db.CourseLookupError):
            tools.get_assignments("pottery", **kw)


if __name__ == "__main__":
    unittest.main()
