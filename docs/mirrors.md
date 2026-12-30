# osu! 镜像与非 Ranked 谱面调查

2026-12-29（UTC）核查。调查只读取目录、公开赛事选曲表和元数据，未下载歌曲、试听或完整谱面包。已有官方快照只用于格式与统计分析。

**建议把审核状态和选谱依据分开记录。** Ranked 用作基线。Loved 可以补充风格和高难度，Qualified 需要复核后续状态。Graveyard 中存在正式比赛用谱，优先从有明确选曲记录的赛事寻找。比赛入选说明它适合某项挑战，不能直接推断它适合常规游玩。

## 1. 官方快照覆盖哪些内容

[官网谱面分类](https://osu.ppy.sh/wiki/zh/Beatmap/Category)包含制作中（WIP）、待定（Pending）和坟场（Graveyard）。待定或制作中的谱面连续四周没有更新就可能进入坟场。这个标签本身不评价玩法质量。官网上的社区谱和 [data.ppy.sh](https://data.ppy.sh/) 发布的研究快照是不同范围。

对 `2026_12_01_osu_files.tar.bz2` 中的数字文件名逐一匹配同日的 `osu_beatmaps.sql`。第二张表取自 `2026_12_01_performance_mania_top_1000.tar.bz2`，该包中的谱面表覆盖全部游戏模式。[官方导出脚本](https://github.com/ppy/osu-performance/blob/master/scripts/dump_sample_tables.sh)对谱面和谱面集要求 approved 大于零且未删除。这是 SQL 表的选择条件，不能直接用它给未匹配的文件打标签。

| 范围 | .osu 数 | Ranked | Approved | Qualified | Loved | 未匹配 | Ranked 占全部文件 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 全模式 | 241,875 | 228,696 | 469 | 616 | 11,836 | 258 | 94.55% |
| 全部原生 mania | 32,089 | 27,022 | 0 | 123 | 4,939 | 5 | 84.21% |
| 原生 4–6K | 24,685 | 21,482 | 0 | 105 | 3,097 | 1 | 87.02% |

这三个百分比都以文件为单位，包含未匹配项。每个难度一个文件，同曲可能有多份。没有证据表明快照系统收录了 WIP、Pending 或 Graveyard。就文件内容而言，[.osu](https://osu.ppy.sh/wiki/en/Client/File_formats/osu_%28file_format%29) 给出了按键、长条结束、TimingPoints、事件和资源引用等信息。归档只含 .osu 和目录。[完整 .osz 包](https://osu.ppy.sh/wiki/zh/Beatmap)还可能包含录音、背景、独立故事板和音效。仅凭快照无法做音频配对。

## 2. 先利用已有状态标签

沿用[原先的结构与可用性检查](data.md)，只放宽状态条件，要求已匹配且 `review_flags` 为空。以下是统计分组，未核实使用权或完成盲玩。

| 状态 | 4K | 5K | 6K | 合计 | 谱面集 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Ranked | 19,554 | 712 | 823 | 21,089 | 6,599 |
| Loved | 2,544 | 55 | 221 | 2,820 | 688 |
| Qualified | 103 | 0 | 0 | 103 | 35 |
| 合计 | 22,201 | 767 | 1,044 | 24,012 | 7,322 |

加入 Loved 后 6K 的候选量增加 26.85%。两组单谱星级中位数分别为 Ranked 2.94、Loved 5.19。若训练时未来获准加入这些作品，需要按轨数、星级、按键密度、长条占比分层，防止把来源偏好学成固定难度。Qualified 是时点状态，例如 5960724 在快照里为 Qualified，后续镜像中已标为 Ranked，应按单谱 ID 和版本去重。

## 3. 实际访问结果

| 站点 | 本次验证 | 建议用途 |
| --- | --- | --- |
| [osu.direct](https://osu.direct/api/docs) | [OpenAPI](https://osu.direct/api/docs/json) 的 `/api/v2/beatmaps` 支持每次至多 100 个 ID。5 次请求返回全部 499 个比赛难度，能取状态、模式、轨数、星级、游玩数、版本校验码等 | 已知比赛难度 ID 时优先核对。整套查询只返回集评分，没有逐档投票数 |
| [Nekoha](https://mirror.nekoha.moe/docs/) | [OpenAPI](https://mirror.nekoha.moe/docs/openapi.json) 有状态、模式、属性搜索和多谱面集查询。按集获取后，精确匹配到 476 / 499 个目标难度。部分响应有 ratings 直方图、收藏与可用性信息 | 筛选目录、检查投票量和交叉核对。要复核单谱状态与集状态 |
| [Hinamizawa](https://mirror.hinamizawa.ai/docs/beatmap-info) | details 接口含投票分布，部分谱有变速、时间点、SV 等附加统计。文档说明部分数据与其他镜像共享 | 逐套补充信息，不能把多个镜像的相同结论当作独立投票 |
| [SayoBot](https://osu.sayobot.cn/support) | 实测 `/v2/beatmapinfo` 有状态、收藏量、各难度轨数、星级和游玩量，样本中未见文件校验码和投票分布 | 国内目录查询和辅助比对 |
| [Mino](https://catboy.best/about) 和 [Nerinyan](https://nerinyan.moe/) | Mino 首页和一张谱面集页面请求均返回 502。Nerinyan 首页可访问，API 根地址返回 530 | 属于本次网络和时点的观察，未据此断定站点已关闭 |

另用相同的 8 套谱抽查了 osu.direct、SayoBot 和 Hinamizawa。各站都找到 8 个谱面集，但从集内难度列表只能找到 6 个指定 ID。对比 osu.direct 的单谱查询，两份缺失谱仍能按原 ID 查到记录。这可能涉及存档或版本变化，不能证明对应文件仍可取得。**不要在指定难度缺失时自动替换成同套其他难度。**

### 按轨数做目录检索的误差

Nekoha 分别按 `mode=mania`、`status=graveyard`、`q=cs=K`、`sort=favourites_desc` 取第一页。逐条检查内嵌难度，要求模式为 mania、cs 恰为 K、非转换、未删除、单谱状态为 graveyard。

| 请求轨数 | 返回谱面集 | 至少一份合格难度的集 | 合格难度数 |
| --- | ---: | ---: | ---: |
| 4K | 100 | 99 | 615 |
| 5K | 100 | 43 | 94 |
| 6K | 100 | 78 | 236 |

这是一页按收藏量排序的便利样本，不能用来估计全库规模和合格率。不同轨数的结果也可能包含同一套谱。即使请求里带有轨数，也应逐条检查返回的模式和轨数。

## 4. 用公开选曲记录评估非 Ranked 覆盖率

读取官方 Wiki 选曲表中的单谱 ID 和所在谱面集 ID。4K 取 [2023](https://osu.ppy.sh/wiki/en/Tournaments/MWC/2023_4K)、[2024](https://osu.ppy.sh/wiki/en/Tournaments/MWC/2024_4K)、[2025](https://osu.ppy.sh/wiki/en/Tournaments/MWC/2025_4K)、[2026](https://osu.ppy.sh/wiki/en/Tournaments/MWC/2026_4K) 四届世界杯，6K 取 [6K Autumn Showdown Tournament](https://osu.ppy.sh/wiki/en/Tournaments/6KAST/1)。6K 的 102 个链接去重后为 101 个 ID。按难度 ID 与本地 4–6K 快照做差集，再用上述两家镜像逐项核实。不从这几场比赛外推 5K。

| 选曲来源 | 唯一难度数 | 在快照内 | 快照外 | 快照外且两站一致 |
| --- | ---: | ---: | ---: | ---: |
| 4K MWC 2023 | 102 | 25 | 77 | 69 |
| 4K MWC 2024 | 102 | 22 | 80 | 75 |
| 4K MWC 2025 | 97 | 13 | 84 | 75 |
| 4K MWC 2026 | 97 | 10 | 87 | 5 |
| 6K AST 2023 | 101 | 6 | 95 | 92 |
| 合计 | 499 | 76 | 423 | 316 |

**两站一致的判据**：osu.direct 直接返回目标难度及对应集 ID，Nekoha 的同一套中含有该难度，双方均为指定原生轨数且没有删除标记。再检查单谱状态、文件校验码、Nekoha 的集状态和下载禁用标记。此处没有拿到比赛当天文件的校验码，无法保证现在返回的版本与比赛版相同。数据来自公开索引，尚未读取或验证这些额外谱面的实际键型及音频。

- 423 份中，osu.direct 对应的单谱状态有 407 份 Graveyard、9 份 Pending、4 份 WIP、2 份 Loved、1 份 Qualified。后续状态与快照日期可能不同。
- 316 份一致记录包括 **310 份 Graveyard、3 份 Pending、2 份 Loved、1 份 Qualified**，其中 224 份 4K 和 92 份 6K。其余 107 份需要复核，包含 81 次跨站状态差异、23 次 Nekoha 未匹配、8 次版本差异及 5 次集内状态差异。标记可以重叠。2026 年结果尤其受跨站状态差异影响。
- 在一致组中，Nekoha 的谱面集投票直方图有 244 份合计为零，69 份未提供，只有 3 份存在正票数。**如果要求有评分再筛选，就会丢掉 313 份候选。** 无投票与低评分要分开处理。
- 例如 [2023 年 4K 决赛谱 4310954](https://osu.ppy.sh/beatmapsets/2031745#mania/4310954) 在两家索引里均为 Graveyard，谱面集投票数为 0，但它有明确的比赛选用记录。比赛选用和社区喜好分别提供不同信息。

## 5. 建议的质量筛选流程

1. **核对来源和版本。** 记录谱面、音频、授权范围、平台、单谱 ID、集 ID、版本校验码、查询日期与赛事链接。比赛经常使用变速、剪辑或特殊段落，需核实音频本身及 offset。未核实的保留复核标记。
2. **按作品用途复核。** 优先看 Loved、近期 Qualified 及比赛选用的 Rice、Hybrid、Long Note 类谱。SV 视觉变速、专项练习、超高难挑战单列。WIP 和普通 Pending 需确认是完整歌曲及已完工难度。收藏、播放量和评分可以安排抽检顺序，不作统一硬门槛。
3. **验证实际谱面。** 在可使用的文件上复用原有结构检查。按无尾判玩法重点看按下对音频瞬态与拍点的偏差、长条占轨冲突、同轨再按间隔、和弦密度和手部负担。不把长条尾对齐当成独立击打指标。对异常变速和低网格覆盖片段抽听复核，避免排除切分音、三连音和刻意偏拍。
4. **检验增量价值。** 有授权的样本按录音指纹、剪辑关系与谱面相似度分组去重。先比较 Ranked 基线、增加 Loved、再增加精选赛事谱。固定评估曲目、训练步数、轨数和难度分布，报告分轨节奏 F1、同轨冲突率、按键密度和盲玩评价，防止单纯提高难度掩盖可玩性变化。

[官方快照说明](https://data.ppy.sh/LICENCE.txt)和 [osu! API 文档](https://osu.ppy.sh/docs/)均未将模型训练列为这些服务的预期用途。[社区投稿的权利情况](https://osu.ppy.sh/legal/en/Copyright)也可能因作品而异。镜像元数据可用于发现候选，镜像命中或比赛入选本身不构成谱面与录音的训练许可。

## 本地核查结果

- `data/processed/snapshot_scope.json` 保存归档与同日元数据表的匹配计数。
- `data/processed/metadata.csv` 按 `map_status` 筛选 loved 或 qualified，并要求 `review_flags` 为空，即可复核第 2 节。原 `ranked_qc` 定义保持不变。
- `data/processed/tournament_coverage.csv` 一行一个赛事难度。筛 `in_snapshot=0` 且 `metadata_consistent=1` 得到 316 份候选。`review_flags` 记录不一致项，`nekoha_set_votes` 空值表示未提供投票分布。
- `data/processed/mirror_metadata_check.csv` 保存额外的 8 套小样本在三站的返回结果。其余逐站核验表也在本地同目录。所有数据文件均由 Git 忽略。
