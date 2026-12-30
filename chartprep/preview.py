"""Estimate retained difficulties from existing metadata only, never from audio."""

from __future__ import annotations

import csv
import json
import threading
from collections import Counter
from pathlib import Path

from . import catalog
from .chart import require
from .sources import meets_plays, tournaments


def read_csv(file):
    with file.open(encoding="utf-8-sig", newline="") as f:
        yield from csv.DictReader(f)


def snapshot(folder):
    keep = {
        r["beatmap_id"]
        for r in read_csv(folder / "audio_screening.csv")
        if r["audio_reference"] == "file_named"
    }
    for row in read_csv(folder / "metadata.csv"):
        if row["beatmap_id"] in keep and not row["review_flags"]:
            yield (
                int(row["beatmap_id"]),
                int(row["beatmapset_id"]),
                int(row["keys"]),
                row["map_status"],
                row["map_play_count"],
            )


def pilot(folder, counts):
    by_id = {}
    for file in counts:
        for row in read_csv(file):
            plays = row.get("map_plays", row.get("plays"))
            if plays and plays.isdigit():
                by_id[row["beatmap_id"]] = int(plays)
    for row in read_csv(folder / "pairing_candidates.csv"):
        if row["stage"] == "needs_pairing":
            yield (
                int(row["beatmap_id"]),
                int(row["beatmapset_id"]),
                int(row["keys"]),
                row["status"],
                by_id.get(row["beatmap_id"]),
            )


def summarize(rows, minimum, ranked_too, events):
    keys, statuses = Counter(), Counter()
    total = missing = competitions = 0
    sets = set()
    seen = set()
    for mid, sid, k, status, plays in rows:
        if k not in (4, 5, 6) or mid in seen:
            continue
        seen.add(mid)
        if not meets_plays(status, plays, minimum, ranked_too, tournament=mid in events):
            missing += plays in (None, "")
            continue
        sets.add(sid)
        total += 1
        keys[str(k)] += 1
        statuses[status] += 1
        competitions += mid in events
    return dict(
        before=len(seen),
        charts=total,
        sets=len(sets),
        keys=dict(keys),
        statuses=dict(statuses),
        tournament=competitions,
        missing=missing,
    )


class Preview:
    """Keep only the small columns used by the play count filter, invalidated by file changes."""

    def __init__(self, data, *, output_dir=None):
        self.data = Path(data)
        self.output_dir = output_dir or self.data / "dataset"
        self.cache = {}
        self.lock = threading.Lock()

    def get(self, minimum, ranked_too=False):
        require(0 <= minimum <= 10**10, "最低游玩量超出范围")
        with self.lock:
            return self._read(minimum, ranked_too)

    def _read(self, minimum, ranked_too):
        proc, probe, ds = (self.data / n for n in ("processed", "mirror_probe", "dataset"))
        events = tournaments(self.data)
        result = dict(minimum=minimum, ranked_too=ranked_too, groups={}, audio=None, warnings=[])

        def add(label, files, read):
            if not all(f.is_file() for f in files):
                return
            try:
                stamp = tuple((f, f.stat().st_mtime_ns, f.stat().st_size) for f in files)
                if self.cache.get(label, (None,))[0] != stamp:
                    self.cache[label] = stamp, list(read())
                result["groups"][label] = summarize(
                    self.cache[label][1], minimum, ranked_too, events
                )
            except (OSError, KeyError, ValueError, TypeError, csv.Error):
                result["warnings"].append(label)

        add(
            "snapshot",
            [proc / "metadata.csv", proc / "audio_screening.csv"],
            lambda: snapshot(proc),
        )
        counts = [
            f
            for f in (
                proc / "mwc_nekoha_check.csv",
                proc / "ast_6k_nekoha_check.csv",
                *sorted(probe.glob("search_*.csv")),
            )
            if f.is_file()
        ]
        if counts:
            add("pilot", [probe / "pairing_candidates.csv", *counts], lambda: pilot(probe, counts))
        if catalog.database(self.data).is_file():
            result["groups"]["library"] = summarize(
                catalog.rows(self.data), minimum, ranked_too, events
            )
        index = ds / "catalog-preview.json"
        if index.is_file():

            def candidates():
                record = json.loads(index.read_bytes())
                return record["rows"]

            add("catalog", [index], candidates)
        pointer = self.output_dir / "latest.json"
        if pointer.is_file():
            try:
                last = json.loads(pointer.read_bytes())
                result["audio"] = {k: last[k] for k in ("run", "accepted", "audio", "audio_ms")}
            except (OSError, KeyError, TypeError, ValueError):
                result["warnings"].append("audio")
        return result
