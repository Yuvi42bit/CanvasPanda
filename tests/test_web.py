"""Web search with the real Haystack, on a small web server instead of the internet."""

import contextlib
import io
import logging
import sys
import threading
import types
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import pymupdf

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from canvaspanda import agent, cli, web

FILLER = "<p>" + "Plants grow in many places and people study them every year. " * 60 + "</p>"
ANSWER = "<p>A raisin placed in fresh water swells because of osmosis through its skin.</p>"


def pdf(text):
    document = pymupdf.open()
    document.new_page().insert_text((72, 72), text)
    return document.tobytes()


PAGES = {
    "/good": ("text/html", f"<html><body><nav>Menu Login</nav><article>{FILLER}{ANSWER}{FILLER}<h2>References</h2><p>Osmosis raisin swell water book list</p></article></body></html>".encode()),
    "/file": ("application/pdf", pdf("Osmosis moves water across a membrane.")),
    "/broken": ("application/pdf", b"not a pdf"),
    "/picture": ("image/png", b"x"),
}


class Site(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/away":
            self.send_response(302)
            self.send_header("Location", "http://10.0.0.1/secret")
            self.end_headers()
            return
        kind, body = PAGES.get(self.path, ("text/html", b""))
        self.send_response(200 if self.path in PAGES else 404)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class WebTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.root = f"http://127.0.0.1:{cls.server.server_port}"
        cls.addClassCleanup(cls.server.shutdown)
        web._prepare()

    def setUp(self):
        web._allowed.clear()
        self.real_check = web._check_address

        def check(request):
            if not str(request.url).startswith(self.root):
                self.real_check(request)

        self.results = ["/good", "/file", "/broken", "/missing", "/picture"]
        patches = [
            mock.patch.object(web, "_check_address", check),
            mock.patch.dict("os.environ", {"no_proxy": "*", "NO_PROXY": "*"}),
            mock.patch("haystack_integrations.components.websearch.ddgs.DDGSWebSearch._search",
                       side_effect=lambda *a, **k: self.found()),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def found(self):
        from haystack_integrations.components.websearch.ddgs import DDGSWebSearch

        made = DDGSWebSearch._parse_response(
            [{"title": p, "href": self.root + p, "body": f"about {p}"} for p in self.results])
        return made if isinstance(made, dict) else {"documents": made[0], "links": made[1]}

    def test_search_gives_short_passages_that_fit(self):
        screen = io.StringIO()
        with contextlib.redirect_stdout(screen), contextlib.redirect_stderr(screen):
            result = agent.run_tool(None, "web_search", '{"query": "why does a raisin swell in water osmosis"}')
            logging.getLogger("haystack.x").error("noise")
        self.assertEqual(screen.getvalue(), "")
        text = {p["title"]: " ".join(p["passages"]) for p in result["pages"]}
        self.assertIn("raisin", text["/good"])
        self.assertNotIn("Menu Login", text["/good"])
        self.assertNotIn("book list", text["/good"])
        self.assertIn("membrane", text["/file"])
        self.assertLess(len(str(result)), 8_000)
        self.assertEqual({r["title"] for r in result["other_results"]}, {"/broken", "/missing", "/picture"})
        self.assertIn("127.0.0.1", cli._tool_detail("web_search", result))

        page = agent.run_tool(None, "read_web_page", f'{{"link": "{self.root}/good", "looking_for": "raisin"}}')
        self.assertIn("raisin", " ".join(page["passages"]))

    def test_only_known_links_open(self):
        link = self.root + "/good"
        ask = f'{{"link": "{link}", "looking_for": "raisin"}}'
        self.assertIn("Only links", agent.run_tool(None, "read_web_page", ask)["error"])
        web.allow_links_in(f"Read this ({link}).")
        self.assertIn("passages", agent.run_tool(None, "read_web_page", ask))

    def test_this_computer_and_its_network_are_off_limits(self):
        for address in ("http://127.0.0.1/", "http://localhost/", "http://10.0.0.1/", "http://[::1]/",
                        "http://192.168.1.1/", "http://169.254.169.254/x", "http://router/", "file:///etc/passwd"):
            with self.assertRaises(ValueError, msg=address):
                self.real_check(types.SimpleNamespace(url=address))
        self.assertEqual(web._read([self.root + "/away"]), [])  # a redirect to one

    def test_failures_are_told_to_the_model(self):
        self.results = []
        self.assertIn("error", agent.run_tool(None, "web_search", '{"query": "x"}'))
        with mock.patch.object(self, "found", side_effect=RuntimeError("rate limit")):
            self.assertIn("rate limit", agent.run_tool(None, "web_search", '{"query": "x"}')["error"])
        self.assertIn("error", agent.run_tool(None, "web_search", '{"query": " "}'))


if __name__ == "__main__":
    unittest.main()
