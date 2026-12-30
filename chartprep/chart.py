"""Parse native osu!mania charts and verify the referenced backing recording."""

from __future__ import annotations

import hashlib
import json
import math
import re
import subprocess
import unicodedata
from array import array
from pathlib import Path
from zipfile import ZipFile

FORMATS = {".mp3": "mp3", ".ogg": "ogg", ".opus": "ogg", ".flac": "flac", ".wav": "wav"}
MIB = 1 << 20


class Reject(ValueError):
    """A source or difficulty which cannot enter the dataset."""


def require(ok, reason):
    if not ok:
        raise Reject(reason)


def member_name(name):
    name = name.replace("\\", "/")
    parts = name.split("/")
    require(not any(s in ("", "..") or ":" in s or "\0" in s for s in parts), "unsafe_path")
    clean = "/".join(s for s in parts if s != ".")
    require(clean, "unsafe_path")
    return clean


def normalized(name):
    return unicodedata.normalize("NFC", name).casefold()


class Package:
    """Read named members of a mirror archive without extracting the ZIP tree."""

    def __init__(self, path: Path):
        self.path = path
        self.files = {}
        self.folded = {}
        self.zip = None

    def __enter__(self):
        try:
            self.zip = ZipFile(self.path)
            entries = self.zip.infolist()
            require(len(entries) <= 30000, "too_many_entries")
            for item in entries:
                if not item.is_dir():
                    self.add(item.filename, item)
            self.charts = sorted(n for n in self.files if n.lower().endswith(".osu"))
            require(0 < len(self.charts) <= 1000, "no_or_excessive_charts")
            return self
        except BaseException:
            self.__exit__()
            raise

    def __exit__(self, *_):
        if self.zip:
            self.zip.close()

    def add(self, name, entry):
        name = member_name(name)
        require(name not in self.files, "duplicate_member")
        self.files[name] = entry
        self.folded.setdefault(normalized(name), []).append(name)

    def resolve(self, chart, ref):
        require(ref and ref.casefold() != "virtual", "no_backing_audio")
        name = member_name(chart.removesuffix(chart.split("/")[-1]) + member_name(ref))
        require(Path(name).suffix.lower() in FORMATS, "unsupported_audio")
        if name in self.files:
            return name
        matches = self.folded.get(normalized(name), [])
        require(matches, "missing_audio")
        require(len(matches) == 1, "ambiguous_audio")
        return matches[0]

    def read(self, name, limit):
        entry = self.files[name]
        require(0 < entry.file_size <= limit, "member_size")
        with self.zip.open(entry) as stream:
            blob = stream.read(limit + 1)
        require(0 < len(blob) <= limit, "member_size")
        return blob


def parse(blob):
    try:
        text = blob.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = blob.decode("cp932")
    require(text.lstrip().startswith("osu file format v"), "invalid_osu")
    fields, timing, objects = {}, [], []
    section = ""
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("//"):
            continue
        if line.startswith("["):
            section = line
        elif section in ("[General]", "[Metadata]", "[Difficulty]"):
            key, sep, value = line.partition(":")
            if sep:
                fields[key.strip()] = value.strip()
        elif section == "[TimingPoints]":
            timing.append(line.split(","))
        elif section == "[HitObjects]":
            objects.append(line.split(",", 5))
    require(fields.get("Mode") == "3", "not_mania")
    cs = float(fields["CircleSize"])
    require(cs in (4, 5, 6), "not_4_6k")
    k = int(cs)
    require(int(fields.get("SpecialStyle", 0)) == 0, "special_layout")
    ref = fields.get("AudioFilename", "").strip('"').strip()
    require(ref and ref.casefold() != "virtual", "no_backing_audio")
    red, inherited = [], 0
    for row in timing:
        length = float(row[1])
        if int(row[6]) == 0 if len(row) >= 7 else length < 0:
            inherited += 1
            continue
        meter = int(row[2]) if len(row) > 2 else 4
        when = float(row[0])
        require(
            math.isfinite(when) and 150 <= length <= 2000 and 1 <= meter <= 16, "abnormal_timing"
        )
        red.append([when, length, meter])
    require(red, "no_timing")
    red.sort(key=lambda point: point[0])
    notes, sampled, holds = [], 0, 0
    for row in objects:
        x, _, start, kind = map(int, row[:4])
        require(0 <= x <= 512 and start >= 0, "bad_coordinate_or_time")
        lane = min(x * k // 512, k - 1)
        end = None
        if kind & 128:
            end = int(row[5].split(":", 1)[0])
            require(end - start >= 24, "hold_under_24ms")
            holds += 1
        else:
            require(kind & 1, "unsupported_object")
        sampled += bool(re.search(r"\.(?:mp3|ogg|wav)$", row[-1], re.I))
        notes.append([start, lane, end])
    require(notes, "empty_chart")
    notes.sort(key=lambda n: n[:2])
    free = [-1] * k
    for start, lane, end in notes:
        require(start >= free[lane], "lane_conflict")
        free[lane] = end or start + 1
    info = {
        "beatmap_id": int(fields.get("BeatmapID") or -1),
        "beatmapset_id": int(fields.get("BeatmapSetID") or -1),
        "keys": k,
        "audio_filename": ref,
        "title": fields.get("Title"),
        "title_unicode": fields.get("TitleUnicode"),
        "artist": fields.get("Artist"),
        "artist_unicode": fields.get("ArtistUnicode"),
        "creator": fields.get("Creator"),
        "difficulty": fields.get("Version"),
        "source": fields.get("Source"),
        "tags": fields.get("Tags"),
        "od": fields.get("OverallDifficulty"),
        "hp": fields.get("HPDrainRate"),
        "timing_ms": red,
        "inherited_removed": inherited,
        "bpm_min": round(60000 / max(r[1] for r in red), 5),
        "bpm_max": round(60000 / min(r[1] for r in red), 5),
        "notes": len(notes),
        "holds": holds,
        "first_ms": notes[0][0],
        "last_ms": max(n[2] or n[0] for n in notes),
        "named_samples": sampled,
        "review_dense_samples": sampled * 2 >= len(notes),
        "osu_md5": hashlib.md5(blob, usedforsecurity=False).hexdigest(),
        "osu_sha256": hashlib.sha256(blob).hexdigest(),
    }
    return info, notes


def probe(path: Path):
    """Force a local demuxer. Count decoded frames and reject silent placeholder tracks."""
    fmt = FORMATS[path.suffix.lower()]
    opts = ["-v", "error", "-protocol_whitelist", "file", "-f", fmt, "-i", str(path)]
    common = dict(
        capture_output=True,
        timeout=120,
        stdin=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    p = subprocess.run(
        [
            "ffprobe",
            *opts,
            "-select_streams",
            "a:0",
            "-show_entries",
            "stream=sample_rate,channels,codec_name:stream_tags:format_tags",
            "-of",
            "json",
        ],
        **common,
    )
    require(not p.returncode, "audio_probe_failed")
    result = json.loads(p.stdout)
    require(result.get("streams"), "missing_audio_stream")
    stream = result["streams"][0]
    tags = {
        k.lower(): v
        for owner in (result.get("format", {}), stream)
        for k, v in owner.get("tags", {}).items()
        if k.lower() in {"composer", "artist", "title", "album", "album_artist", "date", "genre"}
    }
    # The downmix is used for QC only. Export the original audio without re-encoding.
    proc = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-xerror",
            *opts,
            "-map",
            "0:a:0",
            "-t",
            "3601",
            "-ac",
            "1",
            "-ar",
            "4000",
            "-f",
            "s16le",
            "pipe:1",
        ],
        **common,
    )
    require(not proc.returncode and proc.stdout, "audio_decode_failed")
    samples = array("h")
    samples.frombytes(proc.stdout)
    ms = round(len(samples) / 4)
    require(1000 <= ms <= 3600000, "audio_length_out_of_range")
    # At least two percent of half-second windows have a peak above about -50 dBFS.
    active = sum(
        any(abs(v) > 100 for v in samples[i : i + 2000]) for i in range(0, len(samples), 2000)
    )
    require(active * 50 >= math.ceil(len(samples) / 2000), "silent_audio")
    return {
        "audio_ms": ms,
        "audio_bytes": path.stat().st_size,
        "audio_codec": stream["codec_name"],
        "sample_rate": int(stream["sample_rate"]),
        "channels": stream["channels"],
        "composer": tags.get("composer"),
        "audio_tags": tags,
        "active_windows": active,
    }
