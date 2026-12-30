# Chart Generator

输入一段音频与固定轨数（4、5、6 轨），输出按时间排列的单点与长条，支持同刻多轨按键。长条需要按住，到期自动解除占轨。**无尾判，不输出变速、SV、拍号或其他视觉效果。**

## 生成训练数据

双击 [start.cmd](start.cmd) 或运行 `python -m chartprep`。需要 Python 3.11+、FFmpeg 和 FFprobe。

- **先缓存目录**　在“镜像下载”点“同步全部目录”。程序逐页保存镜像的 mania 元数据，可暂停和继续。此步骤不下载 `.osu`、音频或整包。可随时在本地按状态、游玩次数和曲名筛选。
- **再选包处理**　勾选谱面集，设置“整包下载并发上限”（默认 16，可选 1–32），点“批量下载并生成数据集”。默认优先下载无视频包，每包处理后只保留合格的原始 `.osu`、去重主音轨和训练索引。分批积累时可勾选“合并上次有效批次”。
- **复用整包**　需要离线重跑时，首次下载前勾选“额外保留完整 .osz 下载包”。之后可用 `python -m chartprep --offline` 启动离线网页，从目录选择已缓存的包。仅同步目录无法生成带音频的数据集。

最新非空结果位于 `data/dataset/latest.json` 指向的批次。默认检索所有状态，Ranked、Loved 和已知比赛难度免游玩量门槛，其他单难度至少 1,000 次游玩。全部难度仍需通过谱面和音频质检。在页面调整门槛或运行 `python -m chartprep --counts` 可离线预览数量。详见[运行与字段说明](docs/chartprep.md)。

### 从 CLI 读取缓存并批量转换

在项目目录运行以下命令，无需启动网页。首次使用时先用 `--sync-catalog` 缓存目录，已同步的目录可直接预览。Windows 下也可将 `python -m chartprep` 换成 `.\start.cmd`。

```powershell
python -m chartprep --sync-status
python -m chartprep --from-cache --status all --min-plays 1000 --limit 20 --dry-run
```

将下方示例 ID 换成已核实的谱面集 ID。命令会并发下载、逐包转换并合并上次有效批次。要生成独立批次，去掉 `--merge-previous`。

```powershell
python -m chartprep --from-cache --set-ids 42 43 --merge-previous
```

用 `--download-dir` 指定临时下载和整包缓存目录，用 `--output-dir` 指定转换结果根目录。两者可单独设置。下面用 `--workers 32` 预览前 100 包和目标路径。确认后去掉 `--dry-run` 执行。要保留通过质检的完整包，加上 `--keep-packages`。

```powershell
python -m chartprep --from-cache --all-matches --limit 100 --workers 32 --download-dir "D:\ChartPrep\packages" --output-dir "E:\ChartPrep\dataset" --dry-run
```

执行成功后，最新有效批次由 `E:\ChartPrep\dataset\latest.json` 指向。再次运行时，`--offline` 从指定下载目录复用整包，`--merge-previous` 从指定转换目录读取上次结果。

也可以用 `--all-matches` 选择筛选范围内的全部可用包。支持 `--query`、`--offset`、`--limit` 和 `--json`。详见[批处理参数与脚本示例](docs/chartprep.md#命令行批处理)。

## 调研记录

已完成纯谱面统计、元数据关联和编码往返验证。转换流程已用合成音频测试，尚未导入真实歌曲、提取模型特征或训练模型。原始节拍信息只用于分析和定位按键。曲子本身可以变速，游戏按固定速度下落。

- [osu! 镜像站实测与非 Ranked 赛事谱调查](docs/mirrors.md)
- [纯谱面批量下载测试与简化后的按键格式](docs/mirror-batch.md)
- [整包目录核对、采样谱排除、训练规模与存储预算](docs/audio-storage.md)
- [音乐编码器、拍点跟踪与自回归生成方案](docs/model.md)

## 第一轮结论

建议用 **Ranked 加结构质检** 定义主要研究样本。2026-12-01 的官方快照中，24,685 份目标谱面里有 21,482 份 Ranked，质检后保留 21,089 份。玩家评分属于谱面集，适合辅助分层。单谱星级表示难度。

非 Ranked 谱面也值得评估。同样的结构检查下，另有 2,820 份 Loved 和 103 份 Qualified 通过。对照四届 4K 世界杯和一届 6K 社区比赛的公开选曲表，发现 423 个快照以外的难度 ID，其中 316 个通过两站元数据核对。这部分还需核验谱面版本、实际可玩性和使用授权。

在质检后的 Ranked 样本上，以原谱红线为时间参考，整拍只能在 ±2 ms 内覆盖 48.81% 的按下。每拍 24 等分能覆盖 98.85%。建议保留原始毫秒，使用细分网格和偏移量，按下时生成各轨动作，为长条另预测持续时间。

配对时要求有独立、可用的完整主音轨。镜像样本中 377 份结构合格谱剔除 1 份 `AudioFilename: virtual` 后，有 376 份待配对。目前没有通过音频实测的训练样本。带按键音效的谱面还需检查主音轨是否完整。

第一轮实验建议冻结音乐编码器，配合高时间分辨率频谱，在已有节拍标注的条件下先检验排谱质量。随后引入自动拍点跟踪，单独测量时间估计误差。
