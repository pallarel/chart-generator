"""Command line and private loopback dashboard."""

from __future__ import annotations

import argparse
import json
import secrets
import sqlite3
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import catalog, cli
from .pipeline import DATA, DEFAULT_WORKERS, MAX_WORKERS, Job, Progress
from .preview import Preview
from .sources import catalog_choices, compact


class Dashboard(ThreadingHTTPServer):
    def __init__(self, args):
        super().__init__(("127.0.0.1", args.port), Handler)
        self.host = f"127.0.0.1:{self.server_port}"
        self.token = secrets.token_hex(24)
        self.url = "http://" + self.host + "/"
        self.page = (
            Path(__file__)
            .with_name("index.html")
            .read_text("utf-8")
            .replace("__TOKEN__", self.token)
            .encode()
        )
        self.defaults = dict(
            minimum=args.min_plays,
            offline=args.offline,
            workers=getattr(args, "workers", DEFAULT_WORKERS),
            max_workers=MAX_WORKERS,
            keep_packages=getattr(args, "keep_packages", False),
            output=str(DATA / "dataset"),
            status=args.status,
            ranked_too=getattr(args, "ranked_too", False),
        )
        self.preview = Preview(DATA)
        self.progress = Progress()
        self.guard = threading.Lock()
        self.worker = None
        self.sync_worker = None

    def synchronize(self):
        with self.guard:
            if self.defaults["offline"]:
                raise ValueError("离线模式无法同步镜像目录")
            sync = catalog.Sync(DATA)
            sync.claim()
            self.sync_worker = threading.Thread(target=sync.run)
            self.sync_worker.start()

    def launch(self, payload):
        with self.guard:
            if self.worker and self.worker.is_alive():
                raise ValueError("已有任务运行中")
            if "source" in payload or "process_matches" in payload:
                raise ValueError("本地导入已移除，请刷新页面后从镜像目录选包")
            report = Progress()
            job = Job(
                report,
                root=DATA,
                workers=payload.get("workers", self.defaults["workers"]),
                minimum=int(payload.get("minimum", 1000)),
                ranked_too=bool(payload.get("ranked_too")),
                catalog_pages=int(payload.get("catalog_pages", 0)),
                status=payload.get("status", "all"),
                start_page=payload.get("start_page", 1),
                query=payload.get("query", ""),
                catalog_run=payload.get("catalog_run"),
                set_ids=payload.get("set_ids"),
                merge_previous=payload.get("merge_previous") is True,
                offline=self.defaults["offline"] or bool(payload.get("offline")),
                keep_packages=payload.get("keep_packages") is True,
            )
            self.progress = report
            report.update(phase="running")
            self.worker = threading.Thread(target=job.run)
            self.worker.start()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, obj, code=200):
        html = isinstance(obj, bytes)
        body = obj if html else compact(obj).encode()
        self.send_response(code)
        self.send_header(
            "Content-Type", ("text/html" if html else "application/json") + "; charset=utf-8"
        )
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'unsafe-inline'; "
            "style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'",
        )
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def allowed(self):
        return self.headers.get("Host") == self.server.host and (
            self.headers.get("Origin", self.server.url[:-1]) == self.server.url[:-1]
        )

    def do_GET(self):
        if not self.allowed():
            return self.send({}, 403)
        if self.path == "/":
            return self.send(self.server.page)
        if self.path == "/state":
            return self.send(self.server.progress.snapshot())
        if self.path == "/config":
            return self.send(self.server.defaults)
        if self.path == "/sync":
            return self.send(catalog.status(DATA))
        self.send({}, 404)

    def do_POST(self):
        if not self.allowed() or self.headers.get("X-Chart-Token") != self.server.token:
            return self.send({}, 403)
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if not 0 < length <= 6 * 1024 * 1024:
                return self.send({}, 400)
            payload = json.loads(self.rfile.read(length))
            if self.path == "/catalog":
                if payload.get("library") is True:
                    return self.send(
                        catalog.choices(
                            DATA,
                            int(payload.get("minimum", 1000)),
                            bool(payload.get("ranked_too")),
                            payload.get("status", "all"),
                        )
                    )
                return self.send(
                    catalog_choices(
                        DATA, int(payload.get("minimum", 1000)), bool(payload.get("ranked_too"))
                    )
                )
            if self.path == "/preview":
                return self.send(
                    self.server.preview.get(
                        int(payload.get("minimum", 1000)), bool(payload.get("ranked_too"))
                    )
                )
            if self.path == "/sync":
                self.server.synchronize()
            elif self.path == "/pause-sync":
                catalog.pause(DATA)
            elif self.path == "/start":
                self.server.launch(payload)
            elif self.path == "/stop":
                self.server.progress.stop.set()
            else:
                return self.send({}, 404)
            self.send({"ok": True})
        except (ValueError, AttributeError, TypeError, OSError, sqlite3.Error, OverflowError) as ex:
            self.send({"error": str(ex)}, 400)


def main(argv=None):
    parser = argparse.ArgumentParser(description="osu!mania 4–6K 数据准备工具", allow_abbrev=False)
    parser.add_argument("--min-plays", type=int, default=1000)
    parser.add_argument(
        "--ranked-too", action="store_true", help="所有难度都执行游玩量门槛，取消全部豁免"
    )
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--counts", action="store_true", help="仅从已有元数据统计候选，不访问网络")
    actions.add_argument("--sync-status", action="store_true", help="查看全量目录同步进度")
    actions.add_argument("--pause-sync", action="store_true", help="请求暂停正在运行的全量目录同步")
    actions.add_argument(
        "--sync-catalog", action="store_true", help="从断点同步全状态 mania 目录，仅缓存元数据"
    )
    parser.add_argument("--offline", action="store_true", help="仅复用已有目录和整包缓存")
    parser.add_argument(
        "--workers",
        "--download-workers",
        type=int,
        default=DEFAULT_WORKERS,
        help=f"整包下载并发上限（1–{MAX_WORKERS}，默认 {DEFAULT_WORKERS}）",
    )
    storage = parser.add_mutually_exclusive_group()
    storage.add_argument(
        "--keep-packages", action="store_true", help="额外保存通过质检的完整下载包"
    )
    storage.add_argument(
        "--no-keep", dest="keep_packages", action="store_false", help="处理后清理临时下载包（默认）"
    )
    parser.set_defaults(keep_packages=False)
    parser.add_argument("--cli", action="store_true", help="要求指定命令行任务，不启动 Web 界面")
    parser.add_argument("--catalog-pages", type=int, default=0, help="仅检索镜像元数据，指定页数")
    parser.add_argument("--start-page", type=int, default=1, help="按页检索的起始页")
    parser.add_argument("--status", default="all", help="all 或以逗号分隔的谱面状态")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--no-browser", action="store_true")
    cli.add_options(parser)
    args = parser.parse_args(argv)
    cli.validate(parser, args)
    batch = args.from_cache or args.from_last_search
    control = args.sync_catalog or args.sync_status or args.pause_sync or args.counts
    if control and (batch or args.catalog_pages or args.merge_previous):
        parser.error("请分别执行目录管理、统计和批量处理命令")
    if args.pause_sync or args.sync_status:
        if args.pause_sync:
            catalog.pause(DATA)
        cli.print_json(catalog.status(DATA))
        return 0
    if args.sync_catalog:
        if args.offline or args.counts:
            parser.error("--sync-catalog 需要联网，不能与 --offline 或 --counts 同用")
        state = catalog.status(DATA)
        if not state["finished"] and not state["running"]:
            sync = catalog.Sync(DATA)
            sync.claim()
            sync.run()
            state = catalog.status(DATA)
        cli.print_json(state)
        return 0 if state["finished"] or state["running"] else 1
    if args.counts:
        counts = Preview(DATA, output_dir=args.output_dir).get(args.min_plays, args.ranked_too)
        print(json.dumps(counts, indent=2))
        return 0
    if batch or args.catalog_pages:
        return cli.execute(DATA, args)
    if args.cli:
        parser.error("请指定 --from-cache、--from-last-search、--catalog-pages 或目录管理命令")
    if args.json:
        parser.error("--json 需要命令行任务")
    with Dashboard(args) as http:
        print(f"ChartPrep  {http.url}   Ctrl+C 退出", flush=True)
        if not args.no_browser:
            webbrowser.open(http.url)
        try:
            http.serve_forever()
        except KeyboardInterrupt:
            http.progress.stop.set()
            if http.sync_worker and http.sync_worker.is_alive():
                catalog.pause(DATA)
                http.sync_worker.join()
            if http.worker:
                http.worker.join()
    return 0


if __name__ == "__main__":
    # Windows can redirect stdout through a legacy code page that lacks some song titles.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    sys.exit(main())
