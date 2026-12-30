"""Build an immutable per-run JSONL index and share content-addressed audio across runs."""

from __future__ import annotations

import errno
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import uuid
from collections import Counter, deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import ExitStack, suppress
from datetime import datetime, timezone
from pathlib import Path
from zipfile import BadZipFile

from . import catalog
from .chart import MIB, Package, Reject, parse, probe, require
from .sources import (
    Mirror,
    catalog_choices,
    catalog_set,
    compact,
    match_chart,
    meets_plays,
    metadata,
    save_bytes,
    selected,
    statuses_for,
    tournaments,
)

DATA = Path(__file__).resolve().parents[1] / "data"
DEFAULT_WORKERS = 16
MAX_WORKERS = 32
SOURCE_ERRORS = (
    ValueError,
    KeyError,
    IndexError,
    TypeError,
    BadZipFile,
    RuntimeError,
    EOFError,
    subprocess.TimeoutExpired,
    OSError,
    OverflowError,
)


class Stopped(Exception):
    pass


class Progress:
    def __init__(self, console=False):
        self.console = console
        self.next_print = 0
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.events = deque(maxlen=100)
        self.active = {}
        self.state = dict(
            phase="idle",
            total=0,
            done=0,
            accepted=0,
            skipped=0,
            audio=0,
            bytes=0,
            current="",
            received=0,
            expected=0,
            stage="idle",
            download_total=0,
            download_active=0,
            download_fraction=0,
            download_done=0,
            download_fetched=0,
            download_cached=0,
            download_failed=0,
            download_bytes=0,
            carried=0,
            result="",
            reasons={},
        )
        self.logfile = None

    def update(self, **values):
        with self.lock:
            self.state.update(values)
            if self.console and self.state["download_total"]:
                self.print_progress(values)

    def transfer(self, label, received=0, expected=0, *, result=None):
        """Account for all concurrent transfers without counting retried bytes twice."""
        with self.lock:
            s = self.state
            if result is None:
                self.active[label] = (received, expected)
            else:
                self.active.pop(label, None)
                if result != "stopped":
                    s["download_done"] += 1
                    s["download_" + result] += 1
                    if result == "fetched":
                        s["download_bytes"] += received
            s["download_active"] = len(self.active)
            s["received"] = sum(size for size, _ in self.active.values())
            sizes = [total for _, total in self.active.values()]
            s["expected"] = sum(sizes) if all(sizes) else 0
            s["download_fraction"] = sum(
                min(0.99, size / total) for size, total in self.active.values() if total
            )
            if self.console:
                self.print_progress({"received": s["received"]})

    def print_progress(self, changes):
        s = self.state
        now = time.monotonic()
        if "done" not in changes and not (changes.get("received") and now >= self.next_print):
            return
        self.next_print = now + 1
        detail = ""
        if s["received"]:
            detail = f" · 进行中 {s['download_active']} 包 {s['received'] / MIB:.1f} MiB"
            if s["expected"]:
                detail += f" ({s['received'] / s['expected']:.0%})"
        print(
            f"下载 {s['download_done']}/{s['download_total']} · 缓存 {s['download_cached']} · "
            f"失败 {s['download_failed']} · 处理 {s['done']}/{s['total']} · "
            f"收录 {s['accepted']} 谱{detail}",
            file=sys.stderr,
            flush=True,
        )

    def log(self, text):
        text = str(text).replace("\n", " ").replace("\r", " ")[:1000]
        line = time.strftime("%H:%M:%S") + "  " + text
        with self.lock:
            self.events.append(line)
            if self.logfile:
                self.logfile.write(line + "\n")
                self.logfile.flush()
        if self.console:
            print(line, file=sys.stderr, flush=True)

    def snapshot(self):
        with self.lock:
            return dict(self.state, log=list(self.events))

    def wait(self, seconds):
        if self.stop.wait(seconds):
            raise Stopped()


def reason(exc):
    return str(exc) if isinstance(exc, Reject) else type(exc).__name__


class Job:
    def __init__(
        self,
        report,
        *,
        root=DATA,
        minimum=1000,
        offline=False,
        catalog_pages=0,
        status="all",
        start_page=1,
        keep_packages=False,
        download_dir=None,
        output_dir=None,
        workers=DEFAULT_WORKERS,
        ranked_too=False,
        query="",
        catalog_run=None,
        set_ids=None,
        merge_previous=False,
    ):
        self.p = report
        self.data = Path(root).resolve()
        self.minimum = int(minimum)
        self.pages = int(catalog_pages)
        self.start_page = int(start_page)
        require(0 <= self.minimum <= 10**10 and 0 <= self.pages <= 100, "参数超出范围")
        require(1 <= self.start_page <= 1000000, "无效的起始页")
        statuses_for(status)
        self.status = status
        require(isinstance(query, str) and len(query) <= 200, "检索词过长")
        self.query = query.strip()
        self.ranked_too = ranked_too
        self.match_sets = set()
        self.keep = keep_packages
        require(
            type(workers) is int and 1 <= workers <= MAX_WORKERS, f"下载并发数应为 1–{MAX_WORKERS}"
        )
        self.workers = workers
        self.client = Mirror(self.data, offline, report)
        if catalog.database(self.data).is_file():
            self.client.catalog_lookup = catalog.cached_set
        self.events = {}
        self.download_dir = Path(download_dir) if download_dir else self.data / "packages"
        self.out = Path(output_dir) if output_dir else self.data / "dataset"
        self.run_id = datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        self.folder = self.out / "runs" / self.run_id
        self.errors = Counter()
        self.ids = set()
        self.audio = {}
        self.audio_bytes = self.audio_ms = 0
        self.reviewed = {}
        self.catalog_run = catalog_run
        self.from_cache = isinstance(catalog_run, str) and catalog_run.startswith("cache-")
        self.merge_previous = merge_previous
        self.previous_run = None
        self.carried = 0
        if self.pages:
            require(
                catalog_run is None and set_ids is None and not merge_previous, "请单独提交已选批次"
            )
        else:
            require(
                isinstance(catalog_run, str) and catalog_run, "请先检索目录或选择要下载的谱面集"
            )
            require(
                isinstance(set_ids, list)
                and 0 < len(set_ids) <= 500000
                and all(type(sid) is int and sid > 0 for sid in set_ids),
                "请选择要下载的谱面集",
            )
            self.match_sets = set(set_ids)
            if self.from_cache:
                choices = catalog.choices(
                    self.data, self.minimum, self.ranked_too, self.status, set_ids=self.match_sets
                )
            else:
                choices = catalog_choices(self.data, self.minimum, self.ranked_too, self.status)
            require(catalog_run == choices["run"], "检索结果已更新，请刷新后重新选择")
            self.status, self.query = choices["status"], self.query or choices["query"]
            for item in choices["sets"]:
                sid = item["id"]
                if sid in self.match_sets and item["available"]:
                    self.reviewed[sid] = dict(
                        beatmapset_id=sid,
                        version=item["version"],
                        maps=item["maps"],
                    )
            require(self.reviewed.keys() == self.match_sets, "存在不可下载或不符合筛选条件的谱面集")

    def reject(self, src, chart, exc):
        if isinstance(exc, OSError) and exc.errno in (errno.ENOSPC, errno.EROFS):
            raise exc
        key = reason(exc)
        self.errors[key] += 1
        self.skips.write(
            compact(dict(package=src, chart=chart, reason=key, detail=str(exc)[:300])) + "\n"
        )
        self.p.update(skipped=self.errors.total(), reasons=dict(self.errors))
        if self.errors[key] <= 2:
            self.p.log(f"跳过 {src} {chart} · {key}")

    def audio_for(self, package, name, last_ms):
        blob = package.read(name, 128 * MIB)
        digest = hashlib.sha256(blob).hexdigest()
        suffix = Path(name).suffix.lower()
        dest = self.out / "audio" / digest[:2] / (digest + suffix)
        if digest in self.audio:
            detail = self.audio[digest]
        else:
            cache = self.data / "cache" / "probe-v1" / (digest + ".json")
            if cache.exists():
                detail = json.loads(cache.read_text("utf-8"))
            else:
                tmp = self.temp / ("probe" + suffix)
                try:
                    tmp.write_bytes(blob)
                    detail = probe(tmp)
                finally:
                    tmp.unlink(missing_ok=True)
                save_bytes(cache, compact(detail).encode("utf-8"))
            detail.update(audio_sha256=digest, audio=dest.relative_to(self.out).as_posix())
        require(last_ms <= detail["audio_ms"] + 250, "audio_too_short")
        if digest not in self.audio:
            if not dest.exists() or dest.stat().st_size != len(blob):
                save_bytes(dest, blob)
            self.audio[digest] = detail
            self.audio_bytes += len(blob)
            self.audio_ms += detail["audio_ms"]
        return detail

    def package(self, path, entry, source):
        before = len(self.ids)
        s, api = source
        sid = entry["beatmapset_id"]
        allowed = set(entry["maps"])
        label = f"{sid}.osz"
        with Package(path) as package:
            decoded = {}
            for position, name in enumerate(package.charts, 1):
                self.p.wait(0)
                self.p.update(current=f"{label} · 检查谱面 {position} / {len(package.charts)}")
                try:
                    raw = package.read(name, 8 * MIB)
                    info, notes = parse(raw)
                    require(
                        info["beatmapset_id"] <= 0 or info["beatmapset_id"] == sid, "wrong_package"
                    )
                    if info["beatmap_id"] > 0 and info["beatmap_id"] not in allowed:
                        continue
                    audio_name = package.resolve(name, info["audio_filename"])
                    b = match_chart(info, s, self.minimum, self.ranked_too, self.events)
                    mid = int(b["id"])
                    if mid not in allowed:
                        continue
                    require(mid > 0 and mid not in self.ids, "duplicate_or_invalid_id")
                    if audio_name not in decoded:
                        decoded[audio_name] = self.audio_for(package, audio_name, info["last_ms"])
                    detail = decoded[audio_name]
                    require(info["last_ms"] <= detail["audio_ms"] + 250, "audio_too_short")
                    meta = metadata(s, b, api, self.events)
                    # Local chart and audio tags belong to this exact version.
                    for key, value in info.items():
                        if key not in ("beatmap_id", "beatmapset_id") and value is not None:
                            if key not in ("od", "hp") or meta.get(key) is None:
                                meta[key] = value
                    digest = info["osu_sha256"]
                    original = self.out / "osu" / digest[:2] / (digest + ".osu")
                    meta.update(
                        detail,
                        osu=original.relative_to(self.out).as_posix(),
                        source_package=path.name,
                        chart_member=name,
                        audio_member=audio_name,
                    )
                    row = dict(
                        beatmap_id=mid, keys=info["keys"], audio=detail["audio"], notes=notes
                    )
                    line, meta_line = compact(row), compact(meta)
                    if not original.exists() or original.stat().st_size != len(raw):
                        save_bytes(original, raw)
                except SOURCE_ERRORS as exc:
                    self.reject(path.name, name, exc)
                    continue
                self.charts.write(line + "\n")
                self.meta.write(meta_line + "\n")
                self.ids.add(mid)
                self.p.update(accepted=len(self.ids), audio=len(self.audio), bytes=self.audio_bytes)
        return len(self.ids) - before

    def transfer(self, entry):
        sid = entry["beatmapset_id"]
        label = f"{sid}.osz"
        result, size = "failed", 0
        self.p.wait(0)
        self.p.transfer(label)
        try:
            if self.from_cache:
                info = catalog.cached_set(self.data, sid)
                require(info, "missing_catalog_set")
            else:
                info = self.client.get(sid)
            file, dest = self.client.acquire(
                entry,
                self.minimum,
                self.download_temp,
                self.ranked_too,
                download_dir=self.download_dir,
                beatmapset=info[0],
                reviewed=self.reviewed,
                events=self.events,
                full=self.keep,
            )
            size = file.stat().st_size
            result = "cached" if file == dest else "fetched"
            return file, dest, info
        except Stopped:
            result = "stopped"
            raise
        finally:
            self.p.transfer(label, size, result=result)

    def process(self):
        require(
            shutil.which("ffmpeg") and shutil.which("ffprobe"),
            "缺少 FFmpeg 或 FFprobe，请加入 PATH 后重试",
        )
        total = len(self.reviewed)
        workers = min(total, self.workers)
        self.p.update(stage="download", total=total, download_total=total)
        self.p.log(f"已选择 {total} 个镜像整包 · 并发上限 {workers}")
        entries = iter(self.reviewed.values())
        pending = {}
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="mirror") as pool:

            def submit():
                self.p.wait(0)
                entry = next(entries, None)
                if entry is not None:
                    pending[pool.submit(self.transfer, entry)] = entry

            try:
                for _ in range(workers):
                    submit()
                done = 0
                while pending:
                    self.p.wait(0)
                    self.p.update(stage="download", current="等待镜像整包")
                    ready, _ = wait(pending, timeout=0.25, return_when=FIRST_COMPLETED)
                    if not ready:
                        continue
                    future = next(iter(ready))
                    entry = pending.pop(future)
                    self.p.wait(0)
                    # At most one worker window of temporary archives including conversion.
                    self.consume(entry, future, done + 1, total)
                    done += 1
                    submit()
            except BaseException:
                self.p.stop.set()
                for future in pending:
                    future.cancel()
                raise

    def consume(self, entry, future, i, total):
        """Only this thread updates the indexes, per-run deduplication and audio probe."""
        label = f"{entry['beatmapset_id']}.osz"
        self.p.update(current=label, stage="process")
        count = 0
        try:
            file, dest, info = future.result()
            count = self.package(file, entry, info)
            if file != dest and self.keep and count:
                dest.parent.mkdir(parents=True, exist_ok=True)
                file.replace(dest)
        except SOURCE_ERRORS as exc:
            self.reject(label, "", exc)
        finally:
            (self.download_temp / label).unlink(missing_ok=True)
        self.charts.flush()
        self.meta.flush()
        self.skips.flush()
        self.p.update(done=i)
        if count or i % 20 == 0:
            self.p.log(f"[{i}/{total}] {label} · 收录 {count} 谱")

    def merge(self):
        """Copy prior rows in lockstep. This run wins on a repeated beatmap ID."""
        pointer = self.out / "latest.json"
        if not self.ids or not pointer.is_file():
            return
        previous = json.loads(pointer.read_bytes())
        run = previous["run"]
        require(re.fullmatch(r"\d{8}-\d{6}-[0-9a-f]{6}", run), "invalid_previous_run")
        folder = self.out / "runs" / run
        self.p.update(stage="merge", current=f"读取 {run}")
        self.previous_run = run
        seen = 0
        with (
            (folder / "charts.jsonl").open(encoding="utf-8") as charts,
            (folder / "metadata.jsonl").open(encoding="utf-8") as metadata_file,
        ):
            for line, sidecar in zip(charts, metadata_file, strict=True):
                self.p.wait(0)
                seen += 1
                meta = json.loads(sidecar)
                mid = meta["beatmap_id"]
                if mid not in self.ids:
                    chart = json.loads(line)
                    require(
                        mid == chart["beatmap_id"] and chart["audio"] == meta["audio"],
                        "misaligned_previous_run",
                    )
                    digest = meta["audio_sha256"]
                    if meta.get("osu"):
                        original = (self.out / meta["osu"]).resolve()
                        require(
                            original.is_relative_to(self.out / "osu") and original.is_file(),
                            "missing_previous_osu",
                        )
                    if digest not in self.audio:
                        path = (self.out / meta["audio"]).resolve()
                        require(
                            path.is_relative_to(self.out / "audio") and path.is_file(),
                            "missing_previous_audio",
                        )
                        self.audio[digest] = {"audio": meta["audio"]}
                        self.audio_bytes += meta["audio_bytes"]
                        self.audio_ms += meta["audio_ms"]
                    if chart["audio"] != self.audio[digest]["audio"]:
                        chart["audio"] = meta["audio"] = self.audio[digest]["audio"]
                        line, sidecar = compact(chart) + "\n", compact(meta) + "\n"
                    self.charts.write(line)
                    self.meta.write(sidecar)
                    self.ids.add(mid)
                    self.carried += 1
                if seen % 100 == 0 or seen == previous["accepted"]:
                    self.p.update(
                        current=f"核对上次批次 · {seen} / {previous['accepted']} 份谱",
                        carried=self.carried,
                        accepted=len(self.ids),
                        audio=len(self.audio),
                        bytes=self.audio_bytes,
                    )
        require(seen == previous["accepted"], "incomplete_previous_run")
        self.p.log(f"合并 {run} · 沿用 {self.carried} 份谱，本次结果优先")

    def catalog(self):
        self.p.update(stage="catalog", total=self.pages)
        unfiltered = {}
        details = {}
        statuses = statuses_for(self.status)
        for offset in range(self.pages):
            page = self.start_page + offset
            self.p.update(current=f"镜像目录 · 第 {page} 页")
            found = False
            for s, url in self.client.search(page, self.status, self.query):
                self.p.wait(0)
                found = True
                for b in selected(s, None):
                    status = b.get("status") or s.get("status")
                    if status not in statuses or b["id"] in unfiltered:
                        continue
                    if s["id"] not in details:
                        details[s["id"]] = catalog_set(s)
                    unfiltered[b["id"]] = (
                        b["id"],
                        s["id"],
                        int(float(b["cs"])),
                        status,
                        b.get("playcount"),
                    )
                    if not meets_plays(
                        status,
                        b.get("playcount"),
                        self.minimum,
                        self.ranked_too,
                        tournament=b["id"] in self.events,
                    ):
                        continue
                    self.meta.write(compact(metadata(s, b, url, self.events)) + "\n")
                    self.ids.add(b["id"])
                    self.match_sets.add(s["id"])
                self.p.update(accepted=len(self.ids))
            self.p.update(done=offset + 1)
            self.p.log(f"第 {page} 页完成，共 {len(self.ids)} 份候选。仅查询元数据")
            if not found:
                self.p.update(total=offset + 1)
                break
        self.p.wait(0)
        save_bytes(
            self.out / "catalog-preview.json",
            compact(
                dict(
                    status=self.status,
                    run=self.run_id,
                    query=self.query,
                    start_page=self.start_page,
                    pages=offset + 1,
                    rows=list(unfiltered.values()),
                    sets=list(details.values()),
                )
            ).encode(),
        )
        self.p.log(f"目录筛选完成 · {len(self.ids)} 个难度 · {len(self.match_sets)} 个谱面集")

    def run(self):
        self.p.update(
            phase="running",
            current="准备数据",
            result=str(self.folder),
            kind="catalog" if self.pages else "dataset",
        )
        phase = "failed"
        try:
            self.folder.mkdir(parents=True, exist_ok=False)
            with ExitStack() as ctx:

                def output(name):
                    return ctx.enter_context(
                        (self.folder / name).open("w", encoding="utf-8", newline="\n")
                    )

                self.p.logfile = output("run.log")
                self.events = tournaments(self.data)
                self.skips = output("skipped.jsonl")
                scope = "全部难度" if self.ranked_too else "除 Ranked、Loved 和比赛谱外"
                self.p.log(
                    f"启动 · {scope} 最低 {self.minimum} 次单谱游玩 · 已知赛谱 {len(self.events)} 份"
                )
                if self.pages:
                    self.meta = output("catalog.jsonl")
                    self.catalog()
                else:
                    self.temp = Path(
                        ctx.enter_context(tempfile.TemporaryDirectory(dir=self.folder))
                    )
                    # Keep the partial archive on the cache volume for atomic promotion.
                    self.download_temp = self.temp
                    if not self.client.offline:
                        self.download_dir.mkdir(parents=True, exist_ok=True)
                        self.download_temp = Path(
                            ctx.enter_context(
                                tempfile.TemporaryDirectory(
                                    prefix=".chartprep-", dir=self.download_dir
                                )
                            )
                        )
                    self.meta = output("metadata.jsonl")
                    self.charts = output("charts.jsonl")
                    self.process()
                    if self.merge_previous:
                        self.merge()
                self.p.wait(0)
                self.p.log(
                    f"完成 · {len(self.ids)} 份 · {len(self.audio)} 条录音 · 跳过 {self.errors.total()}"
                )
            phase = "done"
            state = self.p.snapshot()
            summary = dict(
                run=self.run_id,
                created=datetime.now(timezone.utc).isoformat(),
                kind="catalog" if self.pages else "dataset",
                min_nonranked_plays=self.minimum,
                ranked_too=self.ranked_too,
                catalog_candidates=None
                if self.pages
                else sum(len(e["maps"]) for e in self.reviewed.values()),
                catalog_sets=len(self.match_sets),
                catalog_run=self.catalog_run,
                previous_run=self.previous_run,
                carried=self.carried,
                downloads=dict(
                    fetched=state["download_fetched"],
                    cached=state["download_cached"],
                    failed=state["download_failed"],
                    bytes=state["download_bytes"],
                ),
                accepted=len(self.ids),
                skipped=dict(self.errors),
                audio=len(self.audio),
                audio_bytes=self.audio_bytes,
                audio_ms=self.audio_ms,
                source=self.status if self.pages else "mirror",
                query_status=self.status,
                query=self.query,
            )
            if not self.pages:
                summary.update(
                    download_dir=str(self.download_dir),
                    output_dir=str(self.out),
                    workers=self.workers,
                )
            encoded = compact(summary).encode()
            save_bytes(self.folder / "summary.json", encoded)
            if self.ids:
                key = "catalog-latest.json" if self.pages else "latest.json"
                save_bytes(self.out / key, encoded)
        except (Stopped, KeyboardInterrupt):
            phase = "stopped"
        except Exception as exc:
            phase = "failed"
            self.p.logfile = None
            self.p.log(f"任务失败 · {exc}")
            # A full output volume can also prevent writing the failure reports.
            with suppress(OSError):
                (self.folder / "error.log").write_text(traceback.format_exc(), encoding="utf-8")
        finally:
            self.p.logfile = None
            if phase != "done":
                with (
                    suppress(OSError),
                    (self.folder / "run.log").open("a", encoding="utf-8") as log,
                ):
                    log.write(f"{phase} · incomplete\n")
            self.p.update(phase=phase, current="", expected=0, received=0)
        return phase
