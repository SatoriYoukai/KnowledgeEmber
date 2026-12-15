# 智识火种 · Knowledge Ember

**让普通人失去网络服务后，仍能用手边的设备查阅、理解、传授知识，继续解决现实问题。** KE 把可直接读的中文资料、本地模型和校验恢复工具分开保存。每一层都应有独立的用处。

v0.2 私有工程候选 · 主目标为 Windows x64 · [六份实物已逐件核验，多机交接待测](docs/VALIDATION.md) · `distribution_blocked`

[查看各版实际附带的许可与来源文件](docs/NOTICES.md)。总索引覆盖全系列，单独一份许可不能证明该盘包含对应程序、模型或数据。

如果只准备带走几件文件，先从空目录开始。[按可信附表核对散件](docs/PINS.md)，可以连多出来的文件和空目录一起查出。

## 立即打开

先用不依赖模型的入口。需要文字解释时，可在硬件允许的情况下先试星火 4B。新版社区方案保留 Qwen4 35B-A3B 供手选。[实测记录](docs/VALIDATION.md)分开列出了权重校验、启动、短答、开卷作答和实际得分。

**先留一份能读、能算、能教的副本。** [口袋资料夹](docs/STATIC.md)把小册、按问题查找、机构原文、[实践册](docs/PRACTICE.md)、流水账和纸笔翻格课放进同一个 ZIP。用公开输入可做出约 38 MB 的版本。解压后打开首页或纯文本，不需要安装程序。第三方原件按清单另取。

下载源码后，双击 [core/index.html](core/index.html)，或用文本阅读器打开 [core/KE.txt](core/KE.txt)。两份文件都可单独携带。小册提供家庭联络、物资交接、余量计算、消息核对和停电纸笔教学，支持打印五张 A4。填写过的表单请另存于私人副本。

还可用[一张 A4 保存手册全文](docs/PAPER.md)。前 11 个码直接显示中文，第 12 个可补回缺失的任意一段。HTML 可离线展开全文。另留普通大字打印稿，停电后也能直接阅读。

再选[三项补充阅读](docs/READINGS.md)。用一张纸比较两种纸盒的容积，给瓶子标刻度，或者在英文图解里查工具。每项都配中文题、核对方法和原件页码。三份原件与一份版权公告合计不到 7 MB，按需单独取得。

需要逐笔登记时，把[物资流水账](examples/stockbook/index.html)复制到自己的工作目录。试用虚构的纸张账，先导出再读回，请另一人按纸单复算。[两人练习](examples/stockbook/README.md)还演示了如何用记事本加一栏和撤回改动。浏览器禁用脚本时可直接抄写或打印空表。导出的 JSON 是明文，别放回交给他人的空白盘。

**只想给家人带走一份小册和空表**，可从干净的源码根目录执行以下命令。它按固定路径打包，忽略另存的个人记录。收件人先核对整包摘要，解压后打开 `先读我.txt`。无需安装 Python、下载模型或登录。

```powershell
python -B scripts/ke_pack.py --pocket --out .ke/KE-Pocket.zip
```

[项目架构与验收边界](docs/ARCHITECTURE.md) · [容量取舍](docs/CAPACITY.md) · [下载与制盘计划](docs/PLAN.md) · [检索方式](docs/SEARCH.md) · [第一次交接演练](docs/HANDOFF.md)

**要带走地图、原文和图片识字，又不需要本地模型**，可单独制作[阅读版](docs/READER.md)。成品上限 500 MB。普通浏览器可直接打开小册和查找页。浙江地图和图片识字由 Windows x64 本机服务提供，阅读模式不启用编程接口。

## 给只需要下载清单的人

**给另一位使用者和他的 Agent 一个起点**，用[统一交接包](docs/STARTER.md)。约 851 KB，包含可直接阅读的小册、台账、纸笔课，以及原文、模型、百科和修复工具的独立取件说明。没有仓库权限也能打开首页，按 `routes.json` 选择任务，用 `take/plans.json` 查固定地址和摘要。在源码根目录运行 `python -I -B scripts/ke_starter.py` 可先离线核对包的大小和摘要。

**只重建约 38 MB 的口袋资料夹**，可以带走 [83 KB 静态版重建包](docs/SEED.md)和另存的可信摘要。接收者的 Agent 能用 Python 标准库从十个固定地址取回原件并离线组包。已经从空缓存实际重建，成品摘要与预定 ZIP 一致。这个版本没有历史网页、模型和个人打印稿。

制作端运行 `python -B scripts/ke_pack.py --out .ke/KE-Fetch.zip`，得到六档默认方案和 128 GB 的三组备选。把 ZIP 与独立的 SHA-256 记录交给接收者，即使没有源码仓库权限，也可在解压目录中运行以下命令。只读计划，无需登录。

```powershell
python -I -B ke_fetch.py plan --capacity 128 --json
```

详见[单独下载与断点续传](docs/FETCH.md)。普通取件只需 Python 3.10+ 标准库。地图来源文本的联网步骤另用系统 curl。编译、安装、签名验收、区域底图和历史原文另行处理。完整制盘仍需源码。

**含地图的盘，建议先走[冻结正文路线](docs/PLAN.md)。** 这次重取发现两份来源网页的原始字节变了，但四份交付文本均能按原摘要重现。默认百科入口也曾转到拒绝请求的站点。新版支持两个同版镜像。接收者的独立包用 `--omit-map-pages` 并另验正文，完整源码可直接生成以下计划。

```powershell
python -B scripts/ke_plan.py --capacity 128 --map-text --wiki-mirror kiwix --json
```

## 给制盘 Agent

本仓库保存源代码、小册、测试、许可、版本锁和配方。权重、百科、地图、第三方原件和编译产物从上游单独取得。请先阅读 [AGENTS.md](AGENTS.md)，下列命令在克隆根目录执行。PowerShell 需要 Python 3.10+、curl 和 Windows 的 .NET Framework C# 编译器。

```powershell
$env:PYTHONUTF8 = "1"
python -B scripts/ke_frontier.py
python -B scripts/ke_plan.py --capacity 128 --json
python -B scripts/ke_catalog.py check
python -B prepare-ke.py --profile rescue --plan
```

上述步骤不下载。`ke_plan.py` 可选 8、32、64、128、256、512 GB，输出单份机器可读的[完整计划](docs/PLAN.md)。例如 128 GB 档直取 269 件，共 75,098,983,813 字节，按摘要去重，保留每个安装位置。地图分段请求另算。每个接手者在自己的设备上取件即可，无需原开发机账户或盘符。不要把地图全球源或历史网页快照当作普通下载项。

以下是从空目录制作轻量版的最短路径。每步检查退出码，失败就停止。可选原文包需在制盘前生成，示例下载四份已经锁定的中文 PDF。纯小册和本地助手方案可跳过这一行。

```powershell
.\scripts\build-launcher.ps1 -Test
python -B scripts/prepare-manuals.py --pdf-only --destination package/resources/manuals
python -B prepare-ke.py --profile rescue --budget-bytes 1800000000
python -B scripts/ke_release.py --profile rescue --destination .ke/release-rescue --out .ke/rescue.json --limit-gb 7
python -B scripts/assemble-release.py --config .ke/rescue.json --plan
```

确认计划内 `ready` 为 true、未混入个人资料、缓存和制盘峰值均有空间后，把计划中的 `expected_manifest_sha256` 单独存放，再组装并验盘。

```powershell
$pin = Read-Host '输入计划中预先保存的主清单 SHA-256'
python -B scripts/assemble-release.py --config .ke/rescue.json --expect-manifest $pin
python -B scripts/assemble-release.py --config .ke/rescue.json --verify --manifest-sha256 $pin
python -I -B scripts/ke_integrity.py create .ke/release-rescue .ke/rescue-integrity.json --release-sha256 $pin
```

产物在 `.ke/release-rescue`。另存最后一步生成的分块清单及其独立摘要。可用 `find.html` 搜索已装入的原文和小册。从根目录打开 `guide.html` 或 `Start-KE.exe`。切换档位请使用新的预览、发布和配置路径。

## 把副本交给别人

**还拿得到原盘时，先保留难以重做的部分。** 见[原版保留包](docs/KEEP.md)。个人社区版实测用约 692 MB 保留地图、原文、现场编译件等资料，另存六个安装包后共约 2.04 GB。只靠这些载荷和盘外清单已还原 1,482 项。恢复全部 1,491 项还需九个大文件。完整异地副本优先。

Windows 接收者可直接双击 `KE-Verify.exe` [只读验盘](docs/INTEGRITY.md)，或用 `KE-Recover.exe` [从两份副本恢复](docs/RECOVER.md)。两者无需 Python，分别用 `.\scripts\build-ke-verify.ps1 -Test` 和 `.\scripts\build-ke-recover.ps1 -Test` 制作。工具、分块清单和摘要另存，重要摘要保留一份独立的可信记录。先制作第二份副本并复验，优先异地保管。

制作分块清单需要 Python。另可预留约 6.26% 的额外空间生成 [XOR 校验文件](docs/PARITY.md)，供只剩一份可读介质时修复局部损坏。每组只能修复一个坏块，整盘遗失仍需另一份副本。

**手边没有空间恢复整盘时**，可先[只取回小册或指定原件](docs/SALVAGE.md)。只剩一个受损副本，但另存过校验文件时，可[用 XOR 单独救出一件或一个目录](docs/SALVAGE-XOR.md)。社区版实测，两份小册一起丢失时仍可重建，写入内容合计 35,217 字节。

**两块盘不在一起时**，用[离线补块](docs/BLOCKS.md)为一件文件生成需求单，另一端只需带回缺失的小块。也可向已核准的[模型或百科原站](docs/RANGES.md)按范围取回。第一片 Qwen4 尾部损坏的隔离演练中，两条路径都只需传 2,559,424 字节。重建整件另需完整文件的空间。

接收者没有仓库权限时，制作端可在干净源码中运行 `python -B scripts/ke_pack.py --repair --out .ke/KE-Repair.zip`。另存 ZIP 摘要，解压后先看 `AGENTS.md`。包内只有 Python 脚本、中文说明、来源锁和自检摘要。接收者另备盘外分块清单、可信摘要及可选纠错数据。

## 如何选盘

**日常先用口袋资料夹，完整盘优先选 128 GB。** 社区版实物为 76.88 GB。Qwen4 三片和视觉件已经收齐并核验。官方程序在这台电脑首答前触发内存保护，[独立 CPU 试件](labs/cpu-prefetch/README.md)答对了一道短题。能跑文字助手时，可先试星火 4B。[同一组问题](docs/VALIDATION.md)上它的内容得分最高，但也会算错余量、错把空表当证据。

| 标称介质 | 模型档位 | 估算基础占用 | 适用场景 |
|---|---|---:|---|
| 8 GB | rescue | 1.93 GB | 小册与 1.7B 纯 CPU 保底 |
| 32 GB | field | 10.71 GB | 再加 9B 看图、区域地图、OCR、转写和资料服务 |
| 64 GB | balanced | 41.87 GB | 增加 4B、带图中文维基与编程工具 |
| **128 GB** | **community** | **76.98 GB** | 保留 1.7B、4B、9B，加手选 Qwen4 35B-A3B 和独立运行器 |
| 256 / 512 GB | archive | 96.88 GB | 保留上一代 27B，扩充专业资料和独立恢复空间 |

基础占用按旧版实测模块、上游模型与运行器字节、100 MB 小文件预算估算。**模型档位只决定模型和运行器，资料模块另选。** [容量与取舍](docs/CAPACITY.md)列出每档完整模块和预留。[容量试算页](examples/capacity/index.html)可下载后单独打开。新增资料与恢复空间都是预算，实物占用按封存清单核算。多一份独立副本往往比同一介质内重复文件更有用。

同一张盘也有不同的取舍。运行 `python -B scripts/ke_frontier.py --compare-gb 128`，固定完整资料模块和恢复预留，比较 27B、35B、两者兼备或只带小模型四种组合。选定后用 `python -B scripts/ke_plan.py --capacity 128 --profile community --json` 生成对应下载计划。

- [模型清单](assets.json) · [按档组合](config/profiles.json) · [新模型来源与限制](docs/MODELS.md) · [小模型评测组](config/evaluation/README.md)
- [20 道中文任务与复核办法](evaluation/README.md) · [任务与证据要求](evaluation/tasks.json)
- [资料与工具清单](catalog/modules.json) · [按模块下载与重建](docs/MODULES.md) · [免启动检索](docs/SEARCH.md) · [Windows 构建与组装](docs/BUILD.md)
- [原文筛选与隔离规则](docs/CONTENT.md) · [分块校验和恢复](docs/INTEGRITY.md) · [第三方组件](THIRD-PARTY.md)

## 当前限制

- 旧版六章自编手册已退出制作流程。请停用旧版危险速查条目，勿把历史手册树原样并入新盘。来源、地域、时效与复核状态需要分别判断。
- 资料服务和模型只面向本机。编程工具可能执行本地命令，仅在可信工作区使用。Python、Node、编译器等开发依赖需另备。不要将本机编程接口开放到局域网。
- 新模型兼容、内存需求、冷启动时间、离线能力以目标设备实测为准。macOS 与 Linux 入口暂属候选。模型生成内容可能有误，首先核对来源。
- 文件可下载与允许再分发分别判断。历史 Kiwix 组件、字体与百科媒体等仍有授权问题。仓库没有授予第三方模型、资料和依赖的额外许可。
