"""Installing llama.cpp and downloading models, from a small web server here."""

import hashlib
import io
import sys
import tempfile
import threading
import types
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from canvaspanda import config, downloads, llama

NAMES = ["cudart-llama-bin-win-cuda-12.4-x64.zip", "cudart-llama-bin-win-cuda-13.5-x64.zip",
         "cudart-llama-bin-win-cuda-13.5-arm64.zip", "llama-b9-bin-win-cpu-arm64.zip",
         "llama-b9-bin-win-cpu-x64.zip", "llama-b9-bin-win-cuda-12.4-x64.zip",
         "llama-b9-bin-win-cuda-13.5-x64.zip", "llama-b9-bin-win-cuda-13.5-arm64.zip",
         "llama-b9-bin-win-openvino-2026.5.1-x64.zip", "llama-b9-bin-win-rocm-10.0-x64.zip",
         "llama-b9-bin-win-vulkan-arm64.zip", "llama-b9-bin-win-vulkan-x64.zip"]


def packed(name):
    """A zip with a llama-server that says it sees a card of the kind in its name."""
    kind = next((k for k in ("Vulkan", "CUDA") if k.lower() in name), "")
    card = f"  {kind}0: Test Card (8000 MiB, 7000 MiB free)" if kind else ""
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as file:
        if name.startswith("cudart"):
            file.writestr("cudart64.dll", "x")
        else:
            file.writestr(llama.SERVER_NAME, f"#!/bin/sh\necho 'Available devices:'\necho '{card}'\n")
    return data.getvalue()


class Files(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.asked.append((self.path, self.headers.get("Range")))
        body = self.server.files.get(self.path)
        start = int((self.headers.get("Range") or "bytes=0-")[6:-1])
        self.send_response(404 if body is None else 206 if start else 200)
        body = (body or b"")[start:]
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.server.cut:  # the connection is lost halfway
            body, self.server.cut = body[:len(body) // 2], False
            self.close_connection = True
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class DownloadsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Files)
        self.server.files, self.server.asked, self.server.cut = {}, [], False
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.root = f"http://127.0.0.1:{self.server.server_port}"
        self.folder = Path(folder.name)

        def extract(file, target):
            real_extract(file, target)
            for server in Path(target).rglob(llama.SERVER_NAME):
                server.chmod(0o755)  # Windows needs no such thing

        real_extract = zipfile.ZipFile.extractall
        for patch in (mock.patch.object(config, "DATA_DIR", self.folder),
                      mock.patch.object(downloads, "RELEASES", self.root + "/releases"),
                      mock.patch.object(downloads.platform, "machine", lambda: "AMD64"),
                      mock.patch.object(zipfile.ZipFile, "extractall", extract),
                      mock.patch.dict("os.environ", {"no_proxy": "*", "NO_PROXY": "*"})):
            patch.start()
            self.addCleanup(patch.stop)

    def publish(self):
        import json

        def asset(name, body):
            self.server.files["/" + name] = body
            return {"name": name, "browser_download_url": f"{self.root}/{name}", "size": len(body),
                    "digest": "sha256:" + hashlib.sha256(body).hexdigest()}

        latest = {"tag_name": "v1", "assets": [asset("nightly-tag.txt", b"b9\n")]}
        programs = {"tag_name": "b9", "assets": [asset(n, packed(n)) for n in NAMES]}
        self.server.files["/releases/latest"] = json.dumps(latest).encode()
        self.server.files["/releases/tags/b9"] = json.dumps(programs).encode()
        return programs

    def build(self, name):
        return next(b for b in downloads.BUILDS if b.name == name)

    def install(self, name):
        downloads.install_llama(self.build(name), lambda step: None)

    def test_right_files_for_each_choice(self):
        assets = [{"name": n} for n in NAMES]

        def files(name):
            return [a["name"] for a in downloads._files_for(self.build(name), assets)]

        nvidia = lambda text: mock.patch.object(  # noqa: E731
            downloads.subprocess, "run", return_value=types.SimpleNamespace(stdout=text))
        self.assertEqual(files("ROCm"), ["llama-b9-bin-win-rocm-10.0-x64.zip"])
        self.assertEqual(files("Vulkan"), ["llama-b9-bin-win-vulkan-x64.zip"])
        self.assertEqual(files("CPU"), ["llama-b9-bin-win-cpu-x64.zip"])
        new = ["llama-b9-bin-win-cuda-13.5-x64.zip", "cudart-llama-bin-win-cuda-13.5-x64.zip"]
        old = ["llama-b9-bin-win-cuda-12.4-x64.zip", "cudart-llama-bin-win-cuda-12.4-x64.zip"]
        for text, expected in (("8.9, 591.44\n", new), ("6.1, 591.44\n", old), ("8.9, 560.94\n", old),
                               ("6.1, 591.44\n8.9, 591.44\n", new), ("", new)):
            with nvidia(text):
                self.assertEqual(files("CUDA"), expected, text)
        with mock.patch.object(downloads.platform, "machine", lambda: "ARM64"):
            self.assertEqual(files("Vulkan"), ["llama-b9-bin-win-vulkan-arm64.zip"])
            with self.assertRaises(downloads.DownloadError):
                files("ROCm")

    def test_install(self):
        self.publish()
        self.install("Vulkan")
        self.assertEqual(llama.load_state()["device"], "Vulkan · Test Card")
        self.assertTrue(llama.has_server())
        self.install("CUDA")
        self.assertEqual(llama.load_state()["device"], "CUDA · Test Card")
        self.assertTrue((Path(llama.load_state()["server"]).parent / "cudart64.dll").is_file())
        self.assertEqual([p.name for p in (self.folder / "llama.cpp").iterdir()], ["CUDA-b9"])
        self.install("CPU")
        self.assertEqual(llama.load_state()["device"], "")

    def test_a_card_that_is_not_seen_changes_nothing(self):
        self.publish()
        self.install("Vulkan")
        before = llama.load_state()
        with self.assertRaisesRegex(downloads.DownloadError, "can't see a graphics card"):
            self.install("ROCm")
        self.assertEqual(llama.load_state(), before)
        self.assertTrue(llama.has_server())

    def test_problems_are_explained(self):
        with self.assertRaisesRegex(downloads.DownloadError, "answered 404"):
            self.install("CPU")
        self.publish()
        self.server.files["/llama-b9-bin-win-cpu-x64.zip"] = b"x" * len(packed("llama-cpu"))
        with self.assertRaisesRegex(downloads.DownloadError, "damaged"):
            self.install("CPU")
        self.assertFalse(llama.has_server())

    def offer(self, body):
        self.server.files["/m.gguf"] = body
        offer = downloads.Offer("M", "", "r", "v", "m.gguf", len(body), hashlib.sha256(body).hexdigest())
        real = downloads._download
        patch = mock.patch.object(downloads, "_download",
                                  lambda url, *rest: real(self.root + "/m.gguf", *rest))
        patch.start()
        self.addCleanup(patch.stop)
        return offer

    def test_a_model_download_goes_on_where_it_stopped(self):
        body = bytes(range(256)) * 20_000
        offer, steps = self.offer(body), []
        self.server.cut = True
        with self.assertRaisesRegex(downloads.DownloadError, "go on from there"):
            downloads.get_model(offer, steps.append)
        path = downloads.get_model(offer, steps.append)
        self.assertEqual(Path(path).read_bytes(), body)
        self.assertEqual(self.server.asked[-1][1], f"bytes={2 * downloads.CHUNK}-")
        self.assertIn("100% of 5 MB", steps)
        count = len(self.server.asked)
        downloads.get_model(offer, steps.append)  # it is here already
        self.assertEqual(len(self.server.asked), count)

    def test_escape_and_a_full_disk(self):
        offer = self.offer(b"x" * 3_000_000)
        with self.assertRaises(KeyboardInterrupt):
            downloads.get_model(offer, mock.Mock(side_effect=KeyboardInterrupt))
        with mock.patch.object(downloads.shutil, "disk_usage", return_value=types.SimpleNamespace(free=1)):
            with self.assertRaisesRegex(downloads.DownloadError, "enough space"):
                downloads.get_model(offer, lambda step: None)


if __name__ == "__main__":
    unittest.main()
