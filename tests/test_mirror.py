"""Exercise both clients over loopback with a synthetic, non-musical WAV fixture."""

import errno
import hashlib
import io
import json
import tempfile
import threading
import unittest
import wave
from argparse import Namespace
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, urlopen
from zipfile import ZipFile

from chartprep import __main__ as app
from chartprep import sources


def package(sid=42):
    wav = io.BytesIO()
    with wave.open(wav, "wb") as writer:
        writer.setparams((1, 2, 8000, 0, "NONE", "NONE"))
        writer.writeframes((b"\0\x10" * 8 + b"\0\0" * 8) * 1000)
    buf = io.BytesIO()
    maps = []
    with ZipFile(buf, "w") as archive:
        archive.writestr("charts/Signal.wav", wav.getvalue())
        for mid, keys, state in [(sid * 2 + 17, 4, "ranked"), (sid * 2 + 18, 6, "loved")]:
            raw = f"""osu file format v14
[General]
Mode:3
AudioFilename:signal.wav
[Metadata]
BeatmapSetID:{sid}
BeatmapID:{mid}
[Difficulty]
CircleSize:{keys}
[TimingPoints]
0,500,4,2,1,90,1,0
[HitObjects]
0,192,200,1,0,0:0:0:0:
400,192,500,128,0,900:0:0:0:0:
""".encode()
            archive.writestr(f"charts/{mid}.osu", raw)
            maps.append(
                dict(
                    id=mid,
                    mode="mania",
                    cs=keys,
                    status=state,
                    playcount=500,
                    checksum=hashlib.md5(raw, usedforsecurity=False).hexdigest(),
                )
            )
    blob = buf.getvalue()
    return dict(
        id=sid, title="测试 신호", artist="Fixture", beatmaps=maps, mirror={"file_size": len(blob)}
    ), blob


class MirrorHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.requests.append(self.path)
        url = urlsplit(self.path)
        if url.path == "/search":
            page = parse_qs(url.query)["page"][0]
            entries = [p[0] for p in self.server.packages.values()] if page == "1" else []
            body = json.dumps({"beatmapsets": entries}).encode()
        elif url.path.endswith("/download"):
            sid = int(url.path.split("/")[1])
            if self.server.on_download:
                self.server.on_download(sid)
            if sid in self.server.disabled:
                self.send_error(403)
                return
            body = self.server.packages[sid][1]
        else:
            self.send_error(403)
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class MirrorTests(unittest.TestCase):
    def serve(self, server):
        self.enterContext(server)
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        return server

    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = base / "project"
        self.download = base / "下载 缓存"
        self.out = base / "训练 数据"
        self.dirs = ["--download-dir", str(self.download), "--output-dir", str(self.out)]
        self.enterContext(patch.object(app, "DATA", self.root))
        mirror = ThreadingHTTPServer(("127.0.0.1", 0), MirrorHandler)
        mirror.packages = {42: package()}
        mirror.on_download = None
        mirror.disabled = set()
        mirror.requests = []
        self.mirror = self.serve(mirror)
        url = f"http://127.0.0.1:{mirror.server_port}"
        self.enterContext(patch.object(sources, "NEKO", url))

        def local_request(target, **kwargs):
            if not target.startswith(url + "/"):
                raise AssertionError(f"Unexpected external request: {target}")
            return Request(target, **kwargs)

        self.enterContext(patch.object(sources, "Request", local_request))

    def cli(self, *args, code=0):
        out = io.TextIOWrapper(io.BytesIO(), encoding="gbk", write_through=True)
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                actual = app.main([*args, "--json"])
            except SystemExit as exc:
                actual = exc.code
        result = out.buffer.getvalue().decode("gbk")
        self.assertEqual(actual, code, err.getvalue() + result)
        return json.loads(result) if result else None

    def dashboard(self, offline=False):
        args = Namespace(port=0, min_plays=1000, status="all", offline=offline)
        return self.serve(app.Dashboard(args))

    def api(self, server, path, data=None):
        req = Request(
            server.url + path,
            json.dumps(data).encode() if data is not None else None,
            headers={"X-Chart-Token": server.token},
        )
        with urlopen(req, timeout=5) as response:
            return json.load(response)

    def test_cli_cache_custom_paths_reuse_and_merge(self):
        self.assertTrue(self.cli("--sync-catalog")["finished"])
        batch = ["--from-cache", "--set-ids", "42,42", *self.dirs]
        plan = self.cli(*batch, "--dry-run")
        self.assertEqual(plan["items"][0]["title"], self.mirror.packages[42][0]["title"])
        self.assertEqual(plan["set_ids"], [42])
        self.assertEqual(Path(plan["output_dir"]), self.out)
        self.assertEqual(Path(plan["download_dir"]), self.download)
        self.assertFalse(self.download.exists() or self.out.exists())
        first = self.cli(*batch, "--status", "ranked", "--keep-packages")
        self.assertEqual(first["downloads"]["fetched"], 1)
        self.assertEqual(first["accepted"], 1)
        self.assertEqual(self.mirror.requests[-1], "/42/download")
        self.assertEqual(len(list(self.download.rglob("*.osz"))), 1)
        n = len(self.mirror.requests)
        second = self.cli(*batch, "--status", "loved", "--offline", "--merge-previous")
        self.assertEqual(len(self.mirror.requests), n)
        self.assertEqual(second["downloads"]["cached"], 1)
        self.assertEqual(second["previous_run"], first["run"])
        self.assertEqual((second["accepted"], second["audio"], second["carried"]), (2, 1, 1))
        folder = self.out / "runs" / second["run"]
        self.assertEqual(Path(second["folder"]), folder)
        charts = (folder / "charts.jsonl").read_bytes().splitlines()
        metadata = (folder / "metadata.jsonl").read_bytes().splitlines()
        self.assertEqual(len(charts), 2)
        for line, extra in zip(charts, metadata, strict=True):
            chart, meta = json.loads(line), json.loads(extra)
            self.assertEqual(chart["beatmap_id"], meta["beatmap_id"])
            self.assertTrue((self.out / chart["audio"]).is_file())
            self.assertTrue((self.out / meta["osu"]).is_file())
        self.assertEqual(
            self.cli("--counts", "--output-dir", str(self.out))["audio"]["accepted"], 2
        )
        self.assertFalse((self.root / "dataset").exists() or (self.root / "packages").exists())
        self.assertFalse(any(self.download.glob(".chartprep-*")))

    def test_last_search_default_cleanup_and_isolated_output(self):
        self.cli("--catalog-pages", "1")
        args = ["--from-last-search", "--all-matches", *self.dirs]
        first = self.cli(*args)
        self.assertEqual(self.mirror.requests[-1], "/42/download?noVideo=1")
        self.assertEqual(first["accepted"], 2)
        self.assertEqual(list(self.download.iterdir()), [])
        self.assertFalse((self.root / "dataset/latest.json").exists())
        empty = self.cli(*args, "--offline", code=2)
        self.assertEqual(empty["skipped"], {"offline_package_missing": 1})
        self.assertEqual(json.loads((self.out / "latest.json").read_bytes())["run"], first["run"])

    def test_web_search_and_download(self):
        server = self.dashboard()
        self.assertNotIn("本地导入", server.page.decode())
        self.assertNotIn("source", self.api(server, "config"))
        self.api(server, "start", {"catalog_pages": 1})
        server.worker.join(10)
        result = self.api(server, "catalog", {"library": False})
        self.assertEqual(result["sets"][0]["maps"], [101, 102])
        self.api(server, "start", {"catalog_run": result["run"], "set_ids": [42]})
        server.worker.join(10)
        state = self.api(server, "state")
        self.assertEqual(state["phase"], "done", state["log"])
        self.assertEqual((state["download_done"], state["accepted"], state["audio"]), (1, 2, 1))
        self.assertEqual(state["download_bytes"], len(self.mirror.packages[42][1]))
        self.assertTrue((self.root / "dataset/latest.json").exists())
        self.assertFalse((self.root / "inbox").exists())

    def test_parallel_batch_bound_progress_and_failure_isolation(self):
        self.mirror.packages = {sid: package(sid) for sid in range(42, 50)}
        self.mirror.disabled.add(45)
        self.cli("--sync-catalog")
        server = self.dashboard()
        choices = self.api(server, "catalog", {"library": True})
        reached, release = threading.Event(), threading.Event()
        lock = threading.Lock()
        started = []

        def block(sid):
            with lock:
                started.append(sid)
                if len(started) == 3:
                    reached.set()
            release.wait(8)

        self.mirror.on_download = block
        self.api(
            server,
            "start",
            dict(catalog_run=choices["run"], workers=3, set_ids=list(self.mirror.packages)),
        )
        try:
            self.assertTrue(reached.wait(5))
            state = self.api(server, "state")
            self.assertEqual((state["download_active"], state["download_done"]), (3, 0))
            self.assertEqual(len(started), 3)
        finally:
            release.set()
            server.worker.join(12)
        state = self.api(server, "state")
        self.assertEqual(state["phase"], "done", state["log"])
        self.assertCountEqual(started, self.mirror.packages)
        self.assertEqual(
            (state["download_active"], state["download_done"], state["done"]), (0, 8, 8)
        )
        self.assertEqual((state["download_failed"], state["accepted"], state["audio"]), (1, 14, 1))
        self.assertEqual(
            state["download_bytes"],
            sum(len(b) for sid, (_, b) in self.mirror.packages.items() if sid != 45),
        )
        self.assertFalse(list((self.root / "packages").iterdir()))

    def test_stop_cancels_queued_downloads(self):
        self.mirror.packages = {sid: package(sid) for sid in range(42, 47)}
        run = self.cli("--sync-catalog")["run"]
        server = self.dashboard()
        reached, release = threading.Event(), threading.Event()

        def block(sid):
            reached.set()
            release.wait(8)

        self.mirror.on_download = block
        self.api(
            server, "start", dict(catalog_run=run, workers=2, set_ids=list(self.mirror.packages))
        )
        try:
            self.assertTrue(reached.wait(5))
            self.api(server, "stop", {})
        finally:
            release.set()
            server.worker.join(10)
        state = self.api(server, "state")
        self.assertEqual(state["phase"], "stopped", state["log"])
        self.assertEqual(state["download_active"], 0)
        self.assertLessEqual(sum("/download" in req for req in self.mirror.requests), 2)
        self.assertFalse((self.root / "dataset/latest.json").exists())
        self.assertFalse(list((self.root / "packages").iterdir()))

    def test_disk_full_stops_batch_without_retry_or_replacing_latest(self):
        self.cli("--sync-catalog")
        args = ["--from-cache", "--all-matches", *self.dirs]
        first = self.cli(*args)
        before = len(self.mirror.requests)
        original = Path.open

        def full(path, mode="r", *args, **kwargs):
            if path.suffix == ".osz" and mode == "wb":
                self.assertTrue(path.is_relative_to(self.download))
                raise OSError(errno.ENOSPC, "test disk full")
            return original(path, mode, *args, **kwargs)

        with patch.object(Path, "open", full):
            result = self.cli(*args, code=1)
        self.assertEqual(result["phase"], "failed")
        self.assertEqual(len(self.mirror.requests), before + 1)
        self.assertEqual(json.loads((self.out / "latest.json").read_bytes())["run"], first["run"])
        self.assertFalse(list(self.download.iterdir()))

    def test_shared_backoff_and_redirect_scope(self):
        report = Mock()
        client = sources.Mirror(self.root, False, report)
        url = sources.NEKO + "/42/download"
        with client.slot(url):
            pass
        self.assertFalse(client.next_request)
        now = [100]

        def advance(seconds):
            now[0] += seconds

        report.wait.side_effect = advance
        with patch.object(sources.time, "monotonic", side_effect=lambda: now[0]):
            client.cooldown(url, "17", 2)
            client.cooldown(url, "5", 2)
            with client.slot(sources.NEKO + "/43/download"):
                self.assertEqual(now[0], 117)
        redirect = sources.ArchiveRedirect().redirect_request
        req = Request("https://osu.direct/api/d/42")
        args = (req, None, 302, "Found", {})
        self.assertIsNone(redirect(*args, "https://other.example/42"))
        self.assertIsNone(redirect(*args, "http://storage.osu.direct/42"))
        target = "https://storage.osu.direct/42"
        self.assertEqual(redirect(*args, target).full_url, target)

    def test_no_local_import_or_implicit_download(self):
        for args in (
            ["--input", "song.osz"],
            ["--process-matches"],
            ["--cli"],
            ["--from-cache"],
            self.dirs,
            ["--workers", "0"],
            ["--workers", "33"],
        ):
            self.cli(*args, code=2)
        server = self.dashboard(offline=True)
        for payload in ({}, {"source": "song.osz"}, {"process_matches": True, "catalog_pages": 1}):
            with self.assertRaises(HTTPError) as error:
                self.api(server, "start", payload)
            self.assertEqual(error.exception.code, 400)
            error.exception.close()
        with self.assertRaises(HTTPError) as error:
            self.api(server, "sync", {})
        self.assertEqual(error.exception.code, 400)
        error.exception.close()
        self.assertFalse(self.root.exists())
        self.assertFalse(self.mirror.requests)
