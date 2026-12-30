"""Resumable, metadata-only mirror scan. Commit one complete page at a time."""

from __future__ import annotations

import gzip
import json
import sqlite3
import time
import uuid
from contextlib import closing
from pathlib import Path

from .chart import require
from .sources import Mirror, catalog_set, compact, meets_plays, selected, statuses_for, tournaments


def database(data):
    return Path(data) / "cache" / "mania.sqlite3"


def connect(data):
    return sqlite3.connect(database(data), timeout=10)


def initialize(data):
    database(data).parent.mkdir(parents=True, exist_ok=True)
    with closing(connect(data)) as db, db:
        db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS checkpoint (
                id INTEGER PRIMARY KEY, run TEXT, page INTEGER, last_id INTEGER,
                sets INTEGER, charts INTEGER, finished INTEGER, worker TEXT,
                updated REAL, stop INTEGER, message TEXT
            );
            CREATE TABLE IF NOT EXISTS packages (
                sid INTEGER PRIMARY KEY, page INTEGER, artist TEXT, title TEXT,
                size INTEGER, available INTEGER, version TEXT, raw BLOB
            );
            CREATE TABLE IF NOT EXISTS maps (
                mid INTEGER PRIMARY KEY, sid INTEGER, keys INTEGER, status TEXT, plays INTEGER
            );
            CREATE INDEX IF NOT EXISTS by_set ON maps(sid);
        """)
        db.execute(
            "INSERT OR IGNORE INTO checkpoint VALUES (1,?,0,0,0,0,0,'',0,0,'')",
            ("cache-" + uuid.uuid4().hex,),
        )


def status(data):
    if not database(data).is_file():
        return dict(page=0, sets=0, charts=0, running=False, finished=False, message="")
    with closing(connect(data)) as db:
        db.row_factory = sqlite3.Row
        row = dict(db.execute("SELECT * FROM checkpoint").fetchone())
    row["running"] = bool(row.pop("worker")) and time.time() - row["updated"] < 180
    return row


def pause(data):
    if database(data).is_file():
        with closing(connect(data)) as db, db:
            db.execute("UPDATE checkpoint SET stop=1 WHERE worker!=''")


class Paused(Exception):
    pass


class Sync:
    def __init__(self, data):
        self.data = Path(data)
        self.worker = uuid.uuid4().hex
        self.client = Mirror(self.data, False, self)

    def claim(self):
        initialize(self.data)
        now = time.time()
        with closing(connect(self.data)) as db, db:
            changed = db.execute(
                """UPDATE checkpoint SET worker=?, updated=?, stop=0, message=''
                   WHERE finished=0 AND (worker='' OR updated<?)""",
                (self.worker, now, now - 180),
            )
            require(changed.rowcount, "目录正在同步或已经完整缓存")

    def check(self):
        row = self.db.execute("SELECT worker,stop FROM checkpoint").fetchone()
        if row != (self.worker, 0):
            raise Paused

    def wait(self, seconds):
        end = time.monotonic() + seconds
        while True:
            self.check()
            remain = end - time.monotonic()
            if remain <= 0:
                return
            if remain > 10:
                with self.db:
                    self.db.execute(
                        "UPDATE checkpoint SET updated=? WHERE worker=?", (time.time(), self.worker)
                    )
            time.sleep(min(1, remain))

    def log(self, text):
        with self.db:
            self.db.execute(
                "UPDATE checkpoint SET message=?,updated=? WHERE worker=?",
                (str(text)[:300], time.time(), self.worker),
            )

    def store_page(self, page, last_id, items):
        require(isinstance(items, list), "镜像目录响应格式错误")
        if items:
            require(max(s["id"] for s in items) > last_id, "镜像返回了重复页，已暂停以避免循环")
        count = charts = 0
        with self.db:
            self.check()
            for s in items:
                info = catalog_set(s)
                sid = info["id"]
                inserted = self.db.execute(
                    "INSERT OR IGNORE INTO packages VALUES (?,?,?,?,?,?,?,?)",
                    (
                        sid,
                        page,
                        info["artist"],
                        info["title"],
                        info["size"],
                        info["available"],
                        info["version"],
                        gzip.compress(compact(s).encode(), 1),
                    ),
                )
                if not inserted.rowcount:
                    continue
                count += 1
                last_id = max(last_id, sid)
                for b in selected(s, None):
                    charts += self.db.execute(
                        "INSERT OR IGNORE INTO maps VALUES (?,?,?,?,?)",
                        (
                            b["id"],
                            sid,
                            int(float(b["cs"])),
                            b.get("status") or s["status"],
                            b.get("playcount"),
                        ),
                    ).rowcount
            saved = self.db.execute(
                """UPDATE checkpoint SET page=?,last_id=?,sets=sets+?,charts=charts+?,
                   finished=?,updated=?,message='' WHERE worker=? AND stop=0""",
                (
                    page if items else page - 1,
                    last_id,
                    count,
                    charts,
                    not items,
                    time.time(),
                    self.worker,
                ),
            )
            if not saved.rowcount:
                raise Paused
        return last_id

    def run(self):
        message = ""
        with closing(connect(self.data)) as self.db:
            page, last_id = self.db.execute("SELECT page,last_id FROM checkpoint").fetchone()
            try:
                while True:
                    self.check()
                    page += 1
                    url = Mirror.search_url(page, "all", by_id=True)
                    items = self.client._request(url)["beatmapsets"]
                    last_id = self.store_page(page, last_id, items)
                    if not items:
                        break
            except (Paused, KeyboardInterrupt):
                message = "同步已暂停"
            except Exception as exc:
                message = f"第 {page} 页失败 · {exc}"[:300]
            finally:
                with self.db:
                    self.db.execute(
                        """UPDATE checkpoint SET worker='',stop=0,updated=?,message=?
                           WHERE worker=?""",
                        (time.time(), message, self.worker),
                    )
        return not message


def cached_set(data, sid):
    with closing(connect(data)) as db:
        result = db.execute("SELECT raw,page FROM packages WHERE sid=?", (sid,)).fetchone()
    if not result:
        return None
    return json.loads(gzip.decompress(result[0])), Mirror.search_url(result[1], "all", by_id=True)


def rows(data):
    with closing(connect(data)) as db:
        yield from db.execute("SELECT mid,sid,keys,status,plays FROM maps")


def choices(data, minimum, ranked_too=False, scope="all", *, set_ids=None):
    """Filter cached difficulties without unpacking full beatmapset metadata."""
    require(0 <= minimum <= 10**10, "最低游玩量超出范围")
    allowed = statuses_for(scope)
    if not database(data).is_file():
        return dict(run=None, sets=[], pages=0)
    events = tournaments(data)
    groups = {}
    with closing(connect(data)) as db:
        db.execute("BEGIN")
        run, pages = db.execute("SELECT run,page FROM checkpoint").fetchone()
        query = "SELECT mid,sid,keys,status,plays FROM maps"
        if set_ids is not None:
            db.execute("CREATE TEMP TABLE chosen(sid INTEGER PRIMARY KEY)")
            db.executemany("INSERT INTO chosen VALUES(?)", ((sid,) for sid in set_ids))
            query += " WHERE sid IN chosen"
        for mid, sid, keys, state, plays in db.execute(query):
            if state not in allowed or not meets_plays(
                state, plays, minimum, ranked_too, tournament=mid in events
            ):
                continue
            if sid not in groups:
                artist, title, size, active, version = db.execute(
                    "SELECT artist,title,size,available,version FROM packages WHERE sid=?", (sid,)
                ).fetchone()
                groups[sid] = dict(
                    id=sid,
                    artist=artist,
                    title=title,
                    size=size,
                    available=bool(active),
                    keys=[],
                    maps=[],
                    statuses=[],
                    tournament=False,
                    plays=0,
                )
                if set_ids is not None:
                    groups[sid]["version"] = version
            item = groups[sid]
            item["maps"].append(mid)
            item["plays"] = max(item["plays"], plays or 0)
            item["tournament"] |= mid in events
            if keys not in item["keys"]:
                item["keys"].append(keys)
            if state not in item["statuses"]:
                item["statuses"].append(state)
    result = sorted(groups.values(), key=lambda item: -item["plays"])
    return dict(run=run, status=scope, query="", pages=pages, sets=result)
