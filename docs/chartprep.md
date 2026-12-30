# ChartPrep 使用说明

用 Python 3.11 或更高版本运行。音频检查使用 PATH 中的 `ffprobe` 和 `ffmpeg`，不需要安装 Python 第三方包。目录检索不依赖 FFmpeg。

## 启动

在 Windows 双击 [start.cmd](../start.cmd)，或在项目目录运行 `python -m chartprep`。程序在 127.0.0.1 的随机端口启动镜像下载页面并打开浏览器。控制台显示访问地址，关闭页面不终止任务。按 Ctrl+C 退出服务。

## 先缓存镜像目录

打开“镜像下载”，在“本地同步目录”点“同步全部目录”。程序按谱面集 ID 升序遍历 [Nekoha](https://mirror.nekoha.moe/docs/) 的 mania 检索结果，请求所有状态，排除已删除、不可下载和下架记录。每页最多 100 个谱面集，逐页写入 `data/cache/mania.sqlite3`，直到收到空页。此阶段只缓存元数据。

网页显示已完成页数、镜像谱面集数和原生 4–6K 难度数。镜像没有提供总页数。不同包可能只包含其他键数，游玩次数也会影响候选量。目录同步独立于游玩次数筛选，修改阈值不会重新联网。可以先暂停，之后从第一张未完成的页面继续。若中途请求失败，已提交的页仍可使用。同步期间镜像内容可能变化，结果按 ID 去重。

选择“按页在线检索”可以按关键词、状态、起始页和连续请求页数单独查询，按游玩量降序，每次最多 100 页。结果另存为上次在线检索，不覆盖全量目录。修改在线检索条件后需重新请求。

## 从镜像批量生成数据集

1. 在“本地同步目录”选择状态和最低游玩量。默认所有状态，修改门槛后会重筛并清空选择。“刷新本地候选”会读入新缓存的页。此操作不发起镜像请求。
2. 在“候选谱面集”中按曲名、作者、谱面集 ID 查找。每行显示该包符合条件的键数、状态、难度数和镜像提供的整包大小。表头复选框会选中所有匹配当前查找条件且可下载的行，包括其他候选页。切换查找词或候选页会保留之前的选择。选中总量按原包估算，可能包含可跳过的视频和已有缓存。
3. 每个谱面集只排队一次，单包上限 512 MiB。默认请求 Nekoha 的 `noVideo=1` 版本。使用备用镜像时可能需要传输完整包。收到文件后直接读取 ZIP 中的谱面和其 `AudioFilename` 对应的主音轨，完成质检后写出训练索引。每包处理完都会清理该包的临时下载。可选“额外保留完整 .osz 下载包”，此时至少收录一份谱的完整包会存入 `data/packages/`，同版本可校验 SHA-256 后复用。
4. **整包下载**显示已结束的任务数、进行中的包数和接收字节总量、成功下载量、缓存及失败数。进行中的包未全部提供长度时只显示已收字节。**数据集处理**显示已处理的包数，含下载失败后跳过的包。下方指标按实际收录的难度和独立音频计数。个别包失败不影响后续任务，可从日志和 `skipped.jsonl` 查看原因。

### 并发与磁盘空间

网页的“整包下载并发上限”和 CLI 的 `--workers` 默认都是 16，可设为 1–32。主站 [Nekoha](https://mirror.nekoha.moe/) 标注不限频，程序不再给主站请求加固定间隔。每个批次按站点共享退避时间，遇到 HTTP 429 遵守 `Retry-After`，缺失时默认等待 30 秒。备用站限制为最多 2 路，请求开始至少间隔 1.25 秒。[osu.direct 的公开额度](https://osu.direct/api/docs)还包括每 IP 每 UTC 小时 200 包、每天 8 GiB 和最多 5 路并发。

下载与校验可并行，转换线程从已完成的包中逐个读取，统一去重和写索引。输出行顺序可能随下载速度变化，按 `beatmap_id` 关联即可。全量目录同步和按页检索仍按页顺序执行。

同时存在的临时整包数不超过并发上限。按单包上限 512 MiB 估算，16 路最多占 8 GiB 临时整包空间，32 路最多占 16 GiB。转换结果、质检临时文件和选择保留的完整包另占空间。大批量任务可用 `--offset`、`--limit` 分批执行，后续批次加 `--merge-previous` 累积结果。

默认不导出图片、视频、独立故事板或按键音效。原始 `.osu` 保留文件内的资源引用和事件文本，不能当作资源齐全的游戏安装包。用 `metadata.jsonl` 的 `osu` 与 `audio` 字段配对，两个路径都相对于数据集根目录。旧批次可能只有音频和按键索引。

每次生成独立的新批次。已有非空批次时，网页可选“合并上次有效批次”。本次有新结果时，追加上一批未重复的难度，按 `beatmap_id` 去重，本次结果优先。沿用行保留原筛选结果，不重新应用本次门槛。合并会复制索引行，原始谱面和音频仍然共享。旧批次不变，空结果、异常和中止都不会切换 `latest.json`。

## 缓存复用与停止任务

- **离线**　用 `python -m chartprep --offline` 启动网页，或在批量命令中加 `--offline`。可筛选已同步目录，也可按原条件读取已缓存的检索页。候选列表反映镜像目录，生成数据集还需要之前用“额外保留完整 .osz 下载包”或 `--keep-packages` 保存的整包。缺失时记录 `offline_package_missing`，不会联网补取。
- **停止**　停止会在下一个处理步骤或下载分块生效，正在执行的网络请求、解码或重试可能需要等待。已验证整包、元数据及音频缓存可复用。重新开始会生成新索引，不支持跨进程续传部分 ZIP。

## 命令行批处理

命令行直接调用与网页相同的 Python 任务，无需启动 HTTP 服务、准备 JSON 清单或填写网页令牌。Windows 下可用 `.\start.cmd` 代替 `python -m chartprep`。带选项调用启动脚本时会转发参数、返回退出码。

### 预览与执行

```powershell
python -m chartprep --sync-status
python -m chartprep --from-cache --status all --min-plays 1000 --limit 20 --dry-run
python -m chartprep --from-last-search --status loved --dry-run
```

`--from-cache` 从 SQLite 中已完整写入的页筛选。`--from-last-search` 读取最近一次按页在线检索的候选快照，可继续缩小到指定状态。两者都不会重新请求目录。`--dry-run` 只显示符合条件且可下载的包、难度与原包估算大小，不下载文件或创建数据集批次。
以下 ID 是示例，请替换成核实过的**谱面集 ID**。两种来源均可使用相同参数。

```powershell
python -m chartprep --from-cache --set-ids 42 43 --merge-previous --json
```

这条命令一次完成选包、下载、校验、音频去重和数据集转换。多个 ID 支持空格或逗号分隔，重复 ID 会去重。指定的 ID 如有缺失、禁用或不符合条件，整次选包在下载前终止。默认处理后清理临时包，`--keep-packages` 可额外保留整包。`--offline` 只复用已有整包缓存。

| 选项 | 效果 |
| --- | --- |
| `--all-matches` | 选择筛选和切片后的全部可用包，与 `--set-ids` 互斥。|
| `--query "关键词"` | 缓存模式按曲名、作者或谱面集 ID 做包含匹配。与 `--catalog-pages` 使用时向镜像提交检索词 |
| `--status all`、`--status ranked,loved` | 逐个难度筛选状态，同包其他难度不会自动纳入 |
| `--min-plays 1000`、`--ranked-too` | 与网页游玩量规则一致，后者取消所有免门槛条件 |
| `--offset 20 --limit 10` | 在当前匹配结果中跳过 20 个可用包，最多取 10 个。不能和指定 ID 混用 |
| `--workers 32` | 设置整包下载并发上限，也可写作 `--download-workers`。单个任务默认 16，范围 1–32，设为 1 时串行处理 |
| `--download-dir DIR` | 指定临时下载和整包缓存目录，默认 `data/packages/`。加 `--keep-packages` 才会保留通过质检的完整包。离线复用时指定相同目录 |
| `--output-dir DIR` | 指定转换结果根目录，默认 `data/dataset/`，也可写作 `--convert-dir`。批次索引、原始谱面、音频和 `latest.json` 一起写入这里。可与 `--counts` 配合读取此目录的音频统计 |
| `--merge-previous` | 合并最近有效批次，旧批次文件不变 |
| `--json` | 标准输出写预览或任务摘要 JSON，进度和日志写标准错误。成功摘要中 `folder` 为批次目录，`downloads` 含实际下载数、缓存命中、失败与字节数 |

本地同步目录按入选难度的最高游玩次数降序排列。同步尚在进行时，下一次运行的分页位置可能发生变化。需要精确复用预览结果时，将返回的 `set_ids` 用于执行。以下 PowerShell 示例只预览并打印 ID。

```powershell
$plan = .\start.cmd --from-cache --limit 20 --dry-run --json | ConvertFrom-Json
$plan.items | Format-Table id, artist, title, keys, statuses, size
$plan.set_ids -join ','
```

批次执行完成且非空返回 0，空结果返回 2，运行失败返回 1，处理期间按 Ctrl+C 返回 130。参数用法错误由命令行解析器返回 2。部分包失败时，查看 `downloads.failed` 和 `skipped.jsonl`。

### 分开存放整包和转换结果

从同步目录和上次检索结果选包时都可以指定这两个目录。路径可包含空格，可跨盘。相对路径以运行命令时的工作目录为准，`start.cmd` 会先切换到项目目录。`--dry-run --json` 返回解析后的 `download_dir`、`output_dir`，不会创建目录。示例中的 ID 须换成预览中确认的谱面集 ID。

```powershell
$dirs = @('--download-dir', 'D:\ChartPrep\Packages', '--output-dir', 'E:\ChartPrep\Training Data')
python -m chartprep --from-cache --set-ids 42 43 @dirs --dry-run --json
python -m chartprep --from-cache --set-ids 42 43 @dirs --keep-packages --merge-previous
python -m chartprep --from-cache --set-ids 42 43 @dirs --offline
python -m chartprep --counts --output-dir 'E:\ChartPrep\Training Data'
```

这两个参数只影响当前命令。切换转换目录会分开管理各自的批次、去重文件和 `latest.json`。`--merge-previous` 只合并指定目录中的上次有效批次。镜像目录、按页检索快照和音频质检缓存仍由项目共享。网页使用默认目录。

### 同步、按页检索和统计

```powershell
python -m chartprep
python -m chartprep --sync-catalog
python -m chartprep --sync-status
python -m chartprep --pause-sync
python -m chartprep --start-page 2 --catalog-pages 3 --status all
python -m chartprep --catalog-pages 1 --status ranked,loved
python -m chartprep --catalog-pages 1 --status ranked,loved --offline
python -m chartprep --counts --min-plays 1000
python -m chartprep --counts --min-plays 1000 --ranked-too
python -m chartprep --help
```

命令行 `--sync-catalog` 从断点继续，已到末页时直接返回，网页可查看进度和暂停。全量同步目录长期保存在本地。`--catalog-pages` 只检索元数据，完成后可用 `--from-last-search` 预览或选包。单包元数据缓存默认有效 7 天，离线时允许复用过期记录。

## 快速统计与计数范围

改动最低次数或“所有难度都应用门槛”时，页面从本地重算。命令行 `--counts` 也不发起网络请求。默认 Ranked、Loved 和已知比赛谱豁免，勾选或指定 `--ranked-too` 后所有难度都受门槛限制。需要的次数缺失时跳过。不同来源存在重叠，不可把行相加。

- **官方快照**　读取本地 `data/processed/metadata.csv` 和 `audio_screening.csv`。仅用于估算，已做结构检查和音频引用筛查，不会据此发起下载或训练。
- **镜像试取**　使用 `data/mirror_probe/pairing_candidates.csv` 中的 376 份待配对谱和对应赛池及搜索元数据。样本偏向比赛谱，不能据此估计全站保留率。
- **上次镜像检索**　按已完成检索的状态与页范围保留门槛过滤前的精简数据到 `data/dataset/catalog-preview.json`。改动门槛即可重算。若变更状态或页数，需重新检索。目录统计未检查真实文件、音频和谱面结构。没有缓存的来源不会出现在预览中。
- **音频检查**　读取最近成功且非空的数据集批次，仅显示实测结果，不随预览门槛变化。需要重新生成数据集才能应用新条件。

以 2026-12-01 官方统计快照为例，原生 4–6K 结构合格并排除 `virtual` 后有 23,977 份。按内置比赛索引和默认 1,000 次门槛，保留 23,875 份，覆盖 7,285 个谱面集。若全部难度都应用门槛，则保留 23,453 份，覆盖 7,238 个谱面集。该快照不包含完整的 Graveyard、Pending 或 WIP 目录。

旧版仅豁免 Ranked 时，按谱面集和规范化音频文件名合并为 8,695 组。每组取最晚的末键时刻相加约 439.5 小时。这是截至最后一个物件的估计，可能包含同曲不同倍速和跨包重复，不能作为独立歌曲数或已解码时长。


## 准入与转换

1. 仅取原生 mania 4、5、6 轨。排除转换谱、特殊 N+1 布局、空谱、同轨冲突、短于 24 ms 的长条、异常红线及非预期物件。允许一根长条刚好结束时同轨再次按下。版本核对使用单谱 ID 和镜像提供的 MD5。缺少单谱 ID 时，仅允许在对应谱面集内由校验和唯一命中。
2. Ranked、Loved 以及由单难度 ID 命中比赛索引的谱面默认免游玩次数门槛。其余难度的 `playcount` 需大于等于门槛，默认 1,000 次。豁免只影响游玩量，模式、键数、版本和质检要求保持不变。同一谱面集的其他难度不自动获得比赛豁免。
3. 按谱面所在目录和 `AudioFilename` 配对，优先精确匹配，大小写和 Unicode 归一化仅接受唯一结果。排除 `virtual`、缺失主音轨、损坏、静音占位、时长超出 1 秒至 1 小时范围及末键超过录音末尾 250 ms 以上的谱。支持 MP3、OGG、Opus、FLAC、WAV。检测只用临时的 4 kHz 单声道解码数据，每半秒的峰值超过约 −50 dBFS 算活跃，活跃窗口少于 2% 会被剔除。输出保留原编码。
4. 同时带录音和按键采样时，仅取独立录音，不混入游戏按键声。至少一半物件指定采样文件时标记 `review_dense_samples=true`，建议复核是否缺失主要声部。检测音频存在及长度无法保证毫秒对齐，亦不能证明旋律完整。训练前仍应抽听和检查不同段落的偏移。
5. 绿色继承时间点全部移除。它们可以改变滚速、音量或音效。真实 BPM 变化对应的红线保留在元数据的 `timing_ms`，每项为起点毫秒、每拍毫秒数、每小节拍数。保持原始按键毫秒，音频不拉伸、不裁静音。游戏固定滚速，无尾判。
6. 同一次运行按单谱 ID 去重。音频按文件内容 SHA-256 跨批次复用。不同编码、剪辑或倍速可能仍属于同曲，切分训练与评测时需另做曲目分组。

## 读取结果

以 `--output-dir` 指定的路径为转换根目录，默认 `data/dataset/`。每次运行生成一个 `runs/<run>/` 目录。最后一次成功且非空的训练索引由 `latest.json` 的 `run` 定位。目录检索单独使用项目下的 `data/dataset/catalog-latest.json`。空结果或中止不覆盖之前的成功指针。各次运行共享 `audio/`，不重复保存解码 PCM、背景或视频。

| 文件 | 数据 |
| --- | --- |
| `runs/<run>/charts.jsonl` | 每行一个难度，含 `beatmap_id`、`keys`、相对于数据集根目录的 `audio` 和 `notes` |
| `runs/<run>/metadata.jsonl` | 同顺序按 `beatmap_id` 关联。包含来源、曲目信息、难度、状态、评分、赛事、红线、校验和、音频参数与统计 |
| 项目下 `data/dataset/runs/<run>/catalog.jsonl` | 按页检索时生成的候选目录，按单谱 ID 与实际收录结果关联 |
| `runs/<run>/skipped.jsonl` | 包或难度、排除原因和错误摘要。包级错误记一次 |
| `runs/<run>/run.log`、`summary.json` | 进度日志和成功任务汇总。任务异常另写 `error.log` |
| 项目下 `data/dataset/catalog-preview.json` | 最近一次检索的难度、标题、整包大小和版本信息，供网页选包及重新筛选 |
| `audio/<前两位>/<sha256>.<原扩展名>` | 已通过检查的主音轨 |
| `osu/<前两位>/<sha256>.osu` | 已收录难度的原始谱面文本，按文件内容去重 |
| 项目下 `data/cache/mania.sqlite3` | 全状态目录、原始谱面集元数据与同步进度 |
| 项目下 `data/cache/sets/<id>.json.gz` | 镜像原始谱面集信息、查询地址和获取时间。可补查未平铺的字段 |

`notes` 按开始时间和轨号排序。每项为 `[按下毫秒, 从0开始的轨号, 结束毫秒或null]`，同刻多键分行保存。单点第三项为 null，长条在结束时解除占轨。

```python
import json
from pathlib import Path

root = Path("data/dataset")
run = json.loads((root / "latest.json").read_text("utf-8"))["run"]
folder = root / "runs" / run
with (folder / "charts.jsonl").open(encoding="utf-8") as charts, \
     (folder / "metadata.jsonl").open(encoding="utf-8") as metadata:
    for line, sidecar in zip(charts, metadata, strict=True):
        chart, meta = json.loads(line), json.loads(sidecar)
        assert chart["beatmap_id"] == meta["beatmap_id"]
        audio_path = root / chart["audio"]
        print(audio_path, chart["keys"], len(chart["notes"]), meta["audio_ms"])
        break
```

- `artist` 来自谱面，`composer` 只取音频中明确的作曲家标签，否则为 null。`creator` 来自本地谱面，另存 `set_creator`、`mapper_id` 和可用的 `owners`。
- `stars` 是单谱星级，`set_rating` 与 `rating_histogram` 是社区评分及分布，`set_favourites` 是收藏数，`play_count`、`pass_count`、`set_play_count` 分别是单谱游玩、单谱通过和全包游玩次数。
- [内置赛池索引](../chartprep/tournaments.csv)依据[赛事调研](mirrors.md)的四届 4K MWC 和一届 6K AST，覆盖 499 个难度 ID。可用 `data/tournaments.csv` 追加 `beatmap_id,event,year,stage,pool`。按单难度命中才记 `is_tournament=true`，未命中为 null。目前未覆盖 5K 赛事。

## 验证

```powershell
python -m unittest discover -s tests -v
```

测试使用临时目录、本机测试镜像和合成脉冲信号，验证网页接口、命令行选包、并发上限、停止清理、站点退避、下载转换、离线复用和批次合并。运行转换测试需要 FFmpeg 和 FFprobe。
