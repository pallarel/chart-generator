"""Non-interactive selection and execution using the dashboard's dataset pipeline."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

from . import catalog
from .chart import require
from .pipeline import MAX_WORKERS, Job, Progress
from .sources import catalog_choices


def print_json(value):
    # Escapes round-trip Unicode titles even through legacy Windows console code pages.
    print(json.dumps(value, ensure_ascii=True, separators=(",", ":"), allow_nan=False))


def directory(value):
    if not value.strip():
        raise argparse.ArgumentTypeError("目录不能为空")
    try:
        path = Path(value).expanduser().resolve()
    except (OSError, RuntimeError) as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc
    if path.exists() and not path.is_dir():
        raise argparse.ArgumentTypeError(f"路径不是目录：{path}")
    return path


def set_ids(value):
    try:
        ids = [int(part) for part in value.split(",")]
        if all(0 < sid < 2**63 for sid in ids):
            return ids
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("谱面集 ID 必须是正整数，可用空格或逗号分隔")


def add_options(parser):
    group = parser.add_argument_group("从已有目录批量下载并转换（无需启动网页）")
    src = group.add_mutually_exclusive_group()
    src.add_argument("--from-cache", action="store_true", help="使用本地同步目录 mania.sqlite3")
    src.add_argument("--from-last-search", action="store_true", help="使用上次按页在线检索的结果")
    select = group.add_mutually_exclusive_group()
    select.add_argument(
        "--set-ids",
        nargs="+",
        action="extend",
        type=set_ids,
        metavar="ID",
        help="选择指定谱面集，接受空格或逗号分隔的 ID",
    )
    select.add_argument("--all-matches", action="store_true", help="选中本次筛选范围内的所有可用包")
    group.add_argument(
        "--query", default="", help="缓存中查找曲名、作者或 ID，按页在线检索时传给镜像"
    )
    group.add_argument("--offset", type=int, default=0, help="跳过前 N 个匹配的可用包")
    group.add_argument("--limit", type=int, help="最多选择 N 个包")
    group.add_argument(
        "--download-dir",
        type=directory,
        metavar="DIR",
        help="临时下载及整包缓存目录（默认 data/packages，使用 --keep-packages 留包）",
    )
    group.add_argument(
        "--output-dir",
        "--convert-dir",
        type=directory,
        metavar="DIR",
        help="转换结果根目录，含 runs、audio、osu 和 latest.json（默认 data/dataset）",
    )
    group.add_argument(
        "--dry-run", action="store_true", help="只预览候选、难度和原包大小，不联网、不生成批次"
    )
    group.add_argument(
        "--merge-previous", action="store_true", help="合并上次有效批次，重复难度优先使用本次结果"
    )
    group.add_argument("--json", action="store_true", help="标准输出只写 JSON，进度写到标准错误")


def validate(parser, args):
    batch = args.from_cache or args.from_last_search
    if not 1 <= args.workers <= MAX_WORKERS:
        parser.error(f"--workers 应为 1–{MAX_WORKERS}")
    if args.download_dir and not batch:
        parser.error("--download-dir 需要 --from-cache 或 --from-last-search")
    if args.output_dir and not (batch or args.counts):
        parser.error("--output-dir 需要 --from-cache、--from-last-search 或 --counts")
    if batch:
        if args.catalog_pages:
            parser.error("从缓存选包不能与 --catalog-pages 混用")
        if args.offset < 0 or (args.limit is not None and args.limit < 1):
            parser.error("--offset 不能为负，--limit 必须为正")
        if args.set_ids and (args.offset or args.limit is not None):
            parser.error("指定 --set-ids 时无需 --offset 或 --limit")
        if not args.dry_run:
            if not args.set_ids and not args.all_matches:
                parser.error(
                    "请用 --set-ids 指定包或 --all-matches 选择匹配范围，可先用 --dry-run 预览"
                )
    elif args.dry_run or args.set_ids or args.all_matches or args.offset or args.limit is not None:
        parser.error("缓存选包参数需要 --from-cache 或 --from-last-search")
    if args.query and not (batch or args.catalog_pages):
        parser.error("--query 需要缓存选包或 --catalog-pages")
    if args.merge_previous and not batch:
        parser.error("--merge-previous 需要生成数据集的命令")


def selection(data, args):
    """Freeze the set IDs at selection time, even while a sync adds more pages."""
    wanted = {sid for group in args.set_ids or () for sid in group}
    if args.from_cache:
        result = catalog.choices(
            data, args.min_plays, args.ranked_too, args.status, set_ids=wanted or None
        )
        require(result["run"], "未找到本地同步目录，请先运行 python -m chartprep --sync-catalog")
    else:
        result = catalog_choices(data, args.min_plays, args.ranked_too, args.status)
        require(result["run"], "没有上次检索结果，请先用 --catalog-pages 检索")
    query = args.query.strip().casefold()
    items = [
        item
        for item in result["sets"]
        if item["available"]
        and (not wanted or item["id"] in wanted)
        and query in f"{item['title']} {item['artist']} {item['id']}".casefold()
    ]
    missing = wanted.difference(item["id"] for item in items)
    if missing:
        raise ValueError(f"谱面集不存在、不可下载或不符合筛选条件：{sorted(missing)[:20]}")
    count = len(items)
    items = items[args.offset :]
    if args.limit is not None:
        items = items[: args.limit]
    return dict(
        download_dir=str(args.download_dir or data / "packages"),
        output_dir=str(args.output_dir or data / "dataset"),
        workers=args.workers,
        catalog_run=result["run"],
        pages=result.get("pages"),
        matched=count,
        set_ids=[item["id"] for item in items],
        sets=len(items),
        charts=sum(len(item["maps"]) for item in items),
        estimated_bytes=sum(item["size"] for item in items),
        unknown_sizes=sum(not item["size"] for item in items),
        items=items,
    )


def show_plan(plan, args):
    if args.dry_run and args.json:
        print_json(plan)
        return
    output = sys.stdout if args.dry_run else sys.stderr
    print(
        f"匹配 {plan['matched']} 包 · 已选 {plan['sets']} 包 · {plan['charts']} 份难度 · "
        f"原包合计 {plan['estimated_bytes'] / 1e6:.1f} MB（{plan['unknown_sizes']} 包大小未知）",
        file=output,
    )
    if args.dry_run:
        print(
            f"整包缓存 {plan['download_dir']}\n转换目录 {plan['output_dir']}\n下载并发上限 {plan['workers']}"
        )
        for item in plan["items"]:
            keys = "/".join(f"{k}K" for k in sorted(item["keys"]))
            states = ",".join(item["statuses"]) + (" · 比赛" if item["tournament"] else "")
            print(
                f"{item['id']}\t{keys}\t{states}\t{len(item['maps'])} 谱\t"
                f"{item['artist']} - {item['title']}"
            )


def execute(data, args):
    options = {}
    try:
        if args.from_cache or args.from_last_search:
            plan = selection(data, args)
            show_plan(plan, args)
            if args.dry_run or not plan["sets"]:
                if args.json and not args.dry_run:
                    print_json(dict(phase="empty", accepted=0, sets=0))
                return 0 if plan["sets"] else 2
            options = dict(
                catalog_run=plan["catalog_run"],
                set_ids=plan["set_ids"],
                download_dir=args.download_dir,
                output_dir=args.output_dir,
            )
        job = Job(
            Progress(console=True),
            root=data,
            minimum=args.min_plays,
            ranked_too=args.ranked_too,
            offline=args.offline,
            catalog_pages=args.catalog_pages,
            start_page=args.start_page,
            status=args.status,
            query=args.query,
            keep_packages=args.keep_packages,
            workers=args.workers,
            merge_previous=args.merge_previous,
            **options,
        )
        phase = job.run()
        if args.json:
            summary = (
                json.loads((job.folder / "summary.json").read_bytes()) if phase == "done" else {}
            )
            print_json(dict(summary, phase=phase, folder=str(job.folder)))
        else:
            print(job.folder)
        if phase == "stopped":
            return 130
        return (0 if job.ids else 2) if phase == "done" else 1
    except (OSError, ValueError, sqlite3.Error, KeyError) as exc:
        if args.json:
            print_json(dict(phase="failed", error=str(exc)))
        else:
            print(f"无法执行 · {exc}", file=sys.stderr)
        return 1
