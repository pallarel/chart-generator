"""Mirror metadata, catalog selections, and package transfers."""

from __future__ import annotations

import csv
import errno
import gzip
import hashlib
import json
import threading
import time
from collections import defaultdict
from contextlib import contextmanager
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zipfile import BadZipFile

from .chart import MIB, Package, Reject, require

NEKO = "https://mirror.nekoha.moe/api/beatmapsets"
HINAI = "https://mirror.hinamizawa.ai/v3/osu/beatmaps/s"
STATUSES = ("ranked", "loved", "qualified", "approved", "graveyard", "pending", "wip")


def statuses_for(status):
    if status == "all":
        return STATUSES
    parts = status.split(",")
    require(all(s in STATUSES for s in parts), "无效的谱面状态")
    return tuple(parts)


def compact(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def save_bytes(file, body):
    file.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=file.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(body)
            f.close()
            tmp.replace(file)
        finally:
            f.close()
            tmp.unlink(missing_ok=True)


def tournaments(data):
    by_map = defaultdict(list)
    for file, name in [
        (Path(__file__).with_name("tournaments.csv"), "tournament"),
        (data / "tournaments.csv", "local"),
    ]:
        if not file.exists():
            continue
        with file.open(encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                mid = int(row["beatmap_id"])
                entry = {k: row.get(k) for k in ["year", "stage", "pool"]}
                entry["event"] = row.get("event") or name
                if entry not in by_map[mid]:
                    by_map[mid].append(entry)
    return by_map


def meets_plays(status, plays, minimum, ranked_too=False, *, tournament=False):
    if minimum is None or (not ranked_too and (status in ("ranked", "loved") or tournament)):
        return True
    try:
        return int(plays) >= minimum
    except (TypeError, ValueError):
        return False


def quality(s, b, minimum, ranked_too=False, events=()):
    require(not s.get("deleted_at") and not b.get("deleted_at"), "deleted")
    require(
        (b.get("mode") == "mania" or b.get("mode_int") == 3)
        and not b.get("convert")
        and float(b.get("cs") or 0) in (4, 5, 6),
        "not_4_6k",
    )
    status = b.get("status") or s.get("status")
    require(status in STATUSES, "unknown_status")
    if not meets_plays(
        status, b.get("playcount"), minimum, ranked_too, tournament=b.get("id") in events
    ):
        raise Reject("missing_playcount" if b.get("playcount") is None else "low_plays")
    return status


def selected(s, minimum, ranked_too=False, events=()):
    for b in s.get("beatmaps") or []:
        try:
            quality(s, b, minimum, ranked_too, events)
        except Reject:
            continue
        yield b


def metadata(s, b, source, events):
    mid = int(b["id"])
    pool = events.get(mid, [])
    return {
        "beatmapset_id": int(s["id"]),
        "beatmap_id": mid,
        "status": b.get("status") or s.get("status"),
        "set_status": s.get("status"),
        "keys": int(float(b["cs"])),
        "title": s.get("title"),
        "artist": s.get("artist"),
        "set_creator": s.get("creator"),
        "set_creator_id": s.get("user_id"),
        "mapper_id": b.get("user_id"),
        "owners": b.get("owners"),
        "difficulty": b.get("version"),
        "stars": b.get("difficulty_rating"),
        "od": b.get("accuracy"),
        "hp": b.get("drain"),
        "official_bpm": b.get("bpm"),
        "official_length_s": b.get("total_length"),
        "hit_length_s": b.get("hit_length"),
        "pass_count": b.get("passcount"),
        "play_count": b.get("playcount"),
        "set_play_count": s.get("play_count"),
        "set_favourites": s.get("favourite_count"),
        "set_rating": s.get("rating"),
        "rating_histogram": s.get("ratings"),
        "set_ranked_at": s.get("ranked_date"),
        "set_submitted_at": s.get("submitted_date"),
        "last_updated": b.get("last_updated"),
        "genre": s.get("genre"),
        "language": s.get("language"),
        "tags": s.get("tags"),
        "source": s.get("source"),
        "pack_tags": s.get("pack_tags"),
        "is_tournament": True if pool else None,
        "tournaments": pool,
        "mirror_checksum": b.get("checksum"),
        "metadata_source": source,
    }


def match_chart(info, s, minimum, ranked_too=False, events=()):
    candidates = [b for b in s.get("beatmaps", []) if b["id"] == info["beatmap_id"]]
    if info["beatmap_id"] <= 0:
        candidates = [b for b in s.get("beatmaps", []) if b.get("checksum") == info["osu_md5"]]
    require(len(candidates) == 1, "unknown_difficulty")
    b = candidates[0]
    quality(s, b, minimum, ranked_too, events)
    require(float(b["cs"]) == info["keys"], "keys_mismatch")
    if b.get("checksum"):
        require(b["checksum"].lower() == info["osu_md5"], "version_mismatch")
    return b


class ArchiveRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # osu.direct hands its downloads to this host. Never follow a second hop.
        target = urlsplit(newurl)
        if (
            req.full_url.startswith("https://osu.direct/api/d/")
            and target.scheme == "https"
            and target.netloc == "storage.osu.direct"
        ):
            return super().redirect_request(req, fp, code, msg, headers, newurl)
        return None


def downloadable(s):
    return not (
        s.get("deleted_at")
        or s.get("dmca")
        or s.get("unavailable")
        or (s.get("availability") or {}).get("download_disabled")
        or (s.get("mirror") or {}).get("download_disabled")
    )


def archive_version(s):
    # Keep cache keys stable across play-count changes, but not chart edits.
    maps = sorted((b["id"], b.get("checksum")) for b in s["beatmaps"])
    return hashlib.sha256(compact([s.get("last_updated"), maps]).encode()).hexdigest()


def catalog_set(s):
    return dict(
        id=s["id"],
        artist=s.get("artist") or "",
        title=s.get("title") or "",
        size=(s.get("mirror") or {}).get("file_size") or 0,
        available=downloadable(s),
        version=archive_version(s),
    )


def catalog_choices(data, minimum, ranked_too, scope="all"):
    """Reapply the play threshold to the most recent complete search, entirely offline."""
    require(0 <= minimum <= 10**10, "最低游玩量超出范围")
    index = data / "dataset" / "catalog-preview.json"
    if not index.exists():
        return dict(run=None, sets=[])
    record = json.loads(index.read_bytes())
    allowed = statuses_for(scope)
    events = tournaments(data)
    details = {item["id"]: item for item in record.get("sets", [])}
    groups = {}
    for mid, sid, keys, status, plays in record["rows"]:
        if (
            status not in allowed
            or keys not in (4, 5, 6)
            or not meets_plays(status, plays, minimum, ranked_too, tournament=mid in events)
        ):
            continue
        if sid not in groups:
            if sid not in details:
                # Older previews only stored difficulty rows. Reuse their existing set cache.
                try:
                    cached = data / "cache" / "sets" / f"{int(sid)}.json.gz"
                    s = json.loads(gzip.decompress(cached.read_bytes()))["set"]
                    require(s["id"] == sid, "set_id_mismatch")
                    details[sid] = catalog_set(s)
                except (OSError, EOFError, KeyError, TypeError, ValueError):
                    continue
            groups[sid] = dict(details[sid], keys=[], maps=[], statuses=[], tournament=False)
        item = groups[sid]
        item["maps"].append(mid)
        item["tournament"] |= mid in events
        if keys not in item["keys"]:
            item["keys"].append(keys)
        if status not in item["statuses"]:
            item["statuses"].append(status)
    return dict(
        run=record["run"],
        status=record["status"] if scope == "all" else scope,
        query=record.get("query", ""),
        start_page=record.get("start_page", 1),
        pages=record.get("pages"),
        sets=list(groups.values()),
    )


class Mirror:
    def __init__(self, data, offline, report):
        self.data, self.offline, self.report = data, offline, report
        self.cache = data / "cache" / "sets"
        self.local = threading.local()
        self.lock = threading.Lock()
        self.next_request = {}
        self.backup = threading.BoundedSemaphore(2)
        self.catalog_lookup = None

    @property
    def opener(self):
        if not hasattr(self.local, "opener"):
            self.local.opener = build_opener(ArchiveRedirect)
        return self.local.opener

    @contextmanager
    def slot(self, url):
        """Workers share per-host cooldowns. Only backup mirrors have a fixed delay."""
        host = urlsplit(url).netloc
        backup = host != urlsplit(NEKO).netloc
        if backup:
            while not self.backup.acquire(timeout=0.25):
                self.report.wait(0)
        try:
            while True:
                self.report.wait(0)
                with self.lock:
                    now = time.monotonic()
                    delay = self.next_request.get(host, 0) - now
                    if delay <= 0:
                        if backup:
                            self.next_request[host] = now + 1.25
                        break
                self.report.wait(delay)
            yield
        finally:
            if backup:
                self.backup.release()

    def cooldown(self, url, retry, minimum):
        if retry.isdigit():
            seconds = int(retry)
        else:
            try:
                seconds = parsedate_to_datetime(retry).timestamp() - time.time()
            except (TypeError, ValueError, OverflowError):
                seconds = 30
        delay = max(minimum, seconds)
        host = urlsplit(url).netloc
        with self.lock:
            self.next_request[host] = max(self.next_request.get(host, 0), time.monotonic() + delay)
        return delay

    def _request(self, url, dest=None):
        require(not self.offline, "offline")
        limit = (512 if dest else 32) * MIB
        for attempt in range(3):
            try:
                headers = {"User-Agent": "ChartPrep/1.0 (local dataset research)"}
                if not dest:
                    headers["Accept-Encoding"] = "gzip"
                req = Request(url, headers=headers)
                with self.slot(url), self.opener.open(req, timeout=25) as f:
                    size = int(f.headers.get("Content-Length") or 0)
                    require(0 <= size <= limit, "response_too_large")
                    if not dest:
                        if f.headers.get("Content-Encoding") == "gzip":
                            with gzip.GzipFile(fileobj=f) as stream:
                                content = stream.read(limit + 1)
                        else:
                            content = f.read(limit + 1)
                        require(len(content) <= limit, "metadata_too_large")
                        return json.loads(content)
                    self.report.transfer(dest.name, 0, size)
                    received = 0
                    with dest.open("wb") as out:
                        while True:
                            self.report.wait(0)
                            chunk = f.read(128 * 1024)
                            if not chunk:
                                break
                            received += len(chunk)
                            require(received <= limit, "archive_too_large")
                            out.write(chunk)
                            self.report.transfer(dest.name, received, size)
                    require(received and (not size or received == size), "short_download")
                    return
            except (HTTPError, HTTPException, OSError, EOFError, json.JSONDecodeError) as ex:
                if isinstance(ex, OSError) and ex.errno in (errno.ENOSPC, errno.EROFS):
                    raise
                delay = 2 ** (attempt + 1)
                if isinstance(ex, HTTPError):
                    ex.close()
                    if ex.code not in (429, 500, 502, 503, 504):
                        raise
                    retry = ex.headers.get("Retry-After", "")
                    if ex.code == 429 or retry:
                        delay = self.cooldown(url, retry, delay)
                if attempt == 2:
                    if isinstance(ex, HTTPException):
                        raise Reject("incomplete_http_response") from ex
                    raise
                self.report.log(f"{urlsplit(url).hostname} {ex}，{delay:.1f}s 后重试")
                self.report.wait(delay)

    def cache_set(self, s, source):
        record = {"source": source, "fetched_at": int(time.time()), "set": s}
        save_bytes(
            self.cache / f"{int(s['id'])}.json.gz", gzip.compress(compact(record).encode(), 3)
        )

    def get(self, sid):
        require(sid > 0, "no_set_id")
        file = self.cache / f"{sid}.json.gz"
        info = None
        if file.exists() and (self.offline or time.time() - file.stat().st_mtime < 7 * 86400):
            try:
                d = json.loads(gzip.decompress(file.read_bytes()))
                info = (d["set"], d["source"])
            except (OSError, ValueError, KeyError, EOFError):
                self.report.log(f"{sid} 元数据缓存损坏")
        if not info and self.catalog_lookup:
            info = self.catalog_lookup(self.data, sid)
        if not info:
            require(not self.offline, "offline_metadata_missing")
            for base in [NEKO, HINAI]:
                url = f"{base}/{sid}"
                try:
                    obj = self._request(url)
                    require(
                        isinstance(obj, dict) and obj.get("id") == sid and obj.get("beatmaps"),
                        "bad_mirror_metadata",
                    )
                except (OSError, ValueError) as ex:
                    self.report.log(f"{sid} {urlsplit(url).hostname} {ex}")
                    continue
                self.cache_set(obj, url)
                info = (obj, url)
                break
        require(info, "metadata_unavailable")
        require(info[0].get("id") == sid, "set_id_mismatch")
        return info

    @staticmethod
    def search_url(page, status, query="", *, by_id=False):
        params = dict(
            mode="mania",
            status=",".join(statuses_for(status)),
            page=page,
            sort="id" if by_id else "plays",
            order="asc" if by_id else "desc",
            deleted="false",
            unavailable="false",
            dmca="false",
        )
        if query:
            params["q"] = query
        return f"{NEKO}/search?{urlencode(params)}"

    def search(self, page, status, query=""):
        url = self.search_url(page, status, query)
        page_key = hashlib.sha256(url.encode()).hexdigest()
        index = self.data / "cache" / "catalog" / (page_key + ".json")
        if self.offline:
            require(index.exists(), "offline_catalog_missing")
            for sid in json.loads(index.read_bytes()):
                yield self.get(sid)
            return
        result = self._request(url)
        ids = []
        for item in result["beatmapsets"]:
            self.cache_set(item, url)
            ids.append(int(item["id"]))
            yield item, url
        save_bytes(index, compact(ids).encode())

    def acquire(
        self,
        entry,
        minimum,
        temp,
        ranked_too=False,
        *,
        download_dir,
        reviewed,
        beatmapset,
        events=(),
        full=False,
    ):
        """Only fetch a package selected from this job's catalog."""
        sid = entry["beatmapset_id"]
        require(type(sid) is int and sid > 0, "invalid_set_id")
        require(
            reviewed is not None and sid in reviewed and entry == reviewed[sid],
            "unreviewed_archive",
        )
        s = beatmapset
        require(s.get("id") == sid, "set_id_mismatch")
        require(downloadable(s), "download_disabled")
        require(archive_version(s) == entry["version"], "catalog_version_changed")
        eligible = [b for b in selected(s, minimum, ranked_too, events) if b["id"] in entry["maps"]]
        require(eligible, "no_eligible_difficulty")
        folder = download_dir / str(sid)
        prefix = entry["version"] + "-"
        for dest in folder.glob(prefix + "*.osz"):
            if not dest.is_file() or dest.is_symlink():
                continue
            with dest.open("rb") as f:
                digest = hashlib.file_digest(f, "sha256").hexdigest()
            if dest.name == f"{prefix}{digest}.osz":
                return dest, dest
            self.report.log(f"{sid} 整包缓存校验失败，尝试重新下载")
        require(not self.offline, "offline_package_missing")
        part = temp / f"{sid}.osz"
        variant = "" if full else "?noVideo=1"
        for url in (f"{NEKO}/{sid}/download{variant}", f"https://osu.direct/api/d/{sid}"):
            self.report.log(f"下载整包 {sid} · {urlsplit(url).hostname}")
            try:
                self._request(url, part)
                with part.open("rb") as f:
                    digest = hashlib.file_digest(f, "sha256").hexdigest()
                with Package(part) as package:
                    checksums = {b["checksum"].lower() for b in eligible if b.get("checksum")}
                    if checksums:
                        require(
                            any(
                                hashlib.md5(
                                    package.read(name, 8 * MIB), usedforsecurity=False
                                ).hexdigest()
                                in checksums
                                for name in package.charts
                            ),
                            "archive_version_mismatch",
                        )
                return part, folder / f"{prefix}{digest}.osz"
            except (OSError, ValueError, BadZipFile, EOFError) as ex:
                part.unlink(missing_ok=True)
                if isinstance(ex, OSError) and ex.errno in (errno.ENOSPC, errno.EROFS):
                    raise
                self.report.log(f"{sid} {ex}")
                if isinstance(ex, HTTPError) and ex.code in (403, 410, 451):
                    raise Reject("download_disabled") from ex
        raise Reject("download_failed")
