# KE 接手指南

用独立可信摘要核对外层 ZIP，解压到空目录，读 index.html。检查用 Python 3.10+ 标准库，取地图正文另需 curl。

根目录执行 `python -I -B check.py`，只验交接目录。`--sha256` 可选，须填独立可信渠道提供的根目录 SHA256SUMS 摘要，勿填 ZIP 摘要。此处禁增改，多一件即失败。

## 只读计划

根目录按 routes.json 选用 plan_argv，逐条确认退出码为 0。勿提权、联网、建缓存或照搬网页命令。take/plans.json 列来源、六档计划及 128 GB 三种备选。用 capacity.html 试算，单选方案，另验内存和推理效果。

32 GB 起含地图。网页有变，`--omit-map-pages` 后另核四份正文。64 GB 起可选 `--wiki-mirror kiwix`。阅读版按 reader 借 32 GB 表选六模块，52 件共 422,439,119 B（含开发工具），区域底图另计。

## 按需复制

下载前整份复制所选子目录到新工作区，复核 SHA256SUMS，按子包说明操作。

- pocket 读 core/KE.txt，台账另存留空表。扫码还原见 paper.txt，六码卡仅存摘要。
- seed 保持目录名，按 AGENTS.md 从上一级取十份 PDF，补齐前勿开 template。加三课共 44,850,872 B，只加前两课含公告 42,682,178 B。
- practice 打开 index.html，六份 PDF 已含于 seed。
- readings 纸盒 box、量杯 cup、自行车 bike。cup 须同取版权公告。
- take 按模块 plan、取件、复验。去重后保留各安装位置。
- repair 先读其 AGENTS.md。留原件，另备盘外分块清单及可信摘要。

## 红线

计划不授权联网。核用途、授权、缓存、增量及组装空间。只从锁定来源限字节串行取件，按说明重试、验签。勿改系统、代理或登录设置，勿执行下载件。容量、证书、版本、哈希异常即停该项，留原件与断点并报缺口。无历史证据只保留四份直取机构 PDF。

裁图、组装、编译、签名、验收需同版完整工程（见 routes.json 的 source）。

- 禁用 TUNA/USTC/BFSU 的 Kiwix 镜像。禁整取全球底图。浙江沿用冻结 bbox 和多边形，Range 账本累计上限 1 GiB。全国 OSM 默认排除，纳入须规划、取件各加 `--include-national-osm`。
- 核许可锁 config/v03-license-lock.json 和 Tier-A 规则原始字节锁 config/tier-a-rules.json。
- 静态种子压缩、展开均 < 350,000 B，Starter ZIP < 1,000,000 B（发布回归 < 995,000 B），Agent 自举 < 1,048,576 B（< 1 MiB）。
- 严禁改写、自编 Tier-A 医疗急救与净水步骤或剂量。命中 Tier-A 的提示词严禁进入生成模型（0/0），仅返回已核验原件、中立伴随卡及免责、缺口提示。

保留来源与权利说明。分别报告下载、字节校验、设备实测和许可复核。个人候选版，未获整包公开分发授权。
