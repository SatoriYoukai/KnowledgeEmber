# 按模块补齐离线资源

`catalog/modules.json` 列出 10 个非对话模型模块的下载输入、生成脚本、使用依赖和旧版样本哈希。首次克隆可以只验清单。选择模块后才下载。以下命令在仓库根目录运行，校验器只用 Python 3.10+ 标准库。原生构建针对 Windows x64，构建机还可能需要 curl、PowerShell、Node 24、Git、GnuPG 和系统 tar。

## 给接手 Agent 的最短流程

需要浙江地图和中文百科时，先看[已验证的来源选择](PLAN.md)和[地图来源文本](MAP-TEXT.md)。若旧网页已无法重现，可显式用以下命令查看两模块的备用来源。它只读清单，不取文件、裁地图或启动服务。制盘时按完整容量计划先核对四份 TXT，再用 `ke_inputs.py` 的 `fetch`、`verify` 和 `seed`。地图工具仍须另核。这里不会把正文相同记作原网页相同。

```powershell
python -B scripts/ke_inputs.py plan --map-text --wiki-mirror kiwix maps wiki
```

下例只重建地图前端，下载 6,781,682 字节。每一步都要检查退出码。遇错停在该步，尤其不能在预算检查失败后直接启动可能联网的生成脚本。

```powershell
python -B scripts/ke_catalog.py check
python -B scripts/ke_catalog.py plan map-ui --json
python -B scripts/ke_catalog.py fetch --budget-bytes 6781682 map-ui
python -B scripts/ke_catalog.py verify map-ui
python -B scripts/ke_catalog.py seed map-ui
python -B scripts/prepare-map-ui.py
```

- `check` 在本地验证清单格式、安全相对路径、依赖名称、脚本存在性和随仓库提供的固定输入。它不探测远端可用性。
- `plan` 省略模块名时展示全部模块。预算由调用方给出。每条命令可传多个模块，运行依赖仅提示，避免自动拉取巨大文件。
- `fetch` 只取 `kind=download`，按哈希去重。先检查已有缓存和剩余载荷预算，再按序获取，拒绝不安全重定向、错误的长度、摘要或续传区间。中断后重跑同一条命令。计数为响应正文有效字节，不含协议成本、其他脚本流量或最终文件的磁盘空间。
- `verify` 逐个校验所选直接输入。缓存默认为 `.ke/assets/<sha256>.asset`。仅 .NET SDK 使用 `sha512-<sha512>.asset`，原脚本固定[微软 SDK](https://dotnet.microsoft.com/en-us/download/dotnet/10.0)的 SHA-512，长度取自下载响应头。
- `seed` 重新验证缓存，把有 `seed` 字段的文件复制到对应的暂存或派生目录，并为 Kiwix 生成源码缓存索引。已有目标必须相符。缓存与派生副本都占空间，尤其要为 ZIM 额外预留约 26.6 GB。此步不运行下载来的程序。
- `--cache PATH` 适用于 fetch、verify 和 seed。仅 seed 另接受 `--work PATH`，默认 `.ke`。自定义工作目录时，生成脚本也要显式传同一套绝对目录参数。不要混用不同版本的旧输出或把工作目录指向唯一原件。
- `reference --root PATH 模块名` 对比旧版成品中 `reference_files` 列出的少量样本，仅供定位历史版本。新编译的文件可能不同。整包仍需按新生成的清单独立验收。
- 所有相同缓存的写入要串行。异常断电后若 `.ke-catalog.lock` 仍在，确认没有进程在写入再处理旧锁。长度异常、摘要错误、服务器不支持续传时保留原文件，在新缓存重试。固定 URL 过期时可从自己已有的合法副本恢复相同哈希。换版本应同时更新锁、来源和测试。

## 模块与生成步骤

下表每行均假定已对所选模块完成上述 fetch、verify、seed。可先以 `plan --json` 读取直接输入的精确预算。下列脚本的网络访问、最终输出和制盘峰值需另算。

| 模块 | 直接输入字节 | 生成或取用步骤 | 范围 |
|---|---:|---|---|
| wiki | 26,601,056,121 | seed 后从 `.ke/assets-derived/wiki/` 取原名 ZIM | Windows 资料页另需 kiwix。可单独使用现有兼容阅读器，逐项审查媒体署名和分发权限 |
| kiwix | 476,639,414 | `python -B scripts/prepare-kiwix-ucrt64.py --phase acquire` 后再用 `--phase build` | 核验原生包和源码签名后构建 Kiwix 3.8.2，详见下文 |
| maps | 17,982,804 | 全新目录首次 `python -B scripts/prepare-zhejiang-map.py --init-budget`，然后同脚本去掉该参数 | 另有严格 Range 预算。显示需 map-ui、glyphs、ke-web |
| glyphs | 17,556,825 | `node scripts/prepare-map-glyphs.mjs` | 生成 BMP 和扩展汉字段。新盘另验中文地名及稀有字 |
| map-ui | 6,781,682 | `python -B scripts/prepare-map-ui.py` | MapLibre 前端、图标和样式，图层读取依赖地图和本地服务 |
| ocr | 23,508,545 | `python -B scripts/prepare-ocr.py` | 浏览器 OCR 的引擎、语言文件和许可，需 ke-web 提供资源 |
| manuals | 3,239,125 | `python -B scripts/prepare-manuals.py --pdf-only --destination .ke/work/manuals` | 新目标目录，4 份固定 PDF，另有已审旧快照路线 |
| whisper | 804,293,255 | `python -B scripts/prepare-whisper-static.py` | Windows 原生静态工具和小型多语言模型。可另做 [AVX2 转写对照](WHISPER-AVX2.md)，试件不替换通用版或其构建收据 |
| codex | 228,582,419 | `python -B scripts/prepare-codex.py`，随后 `--verify` | 仅编程工具，另配本地模型和工作区。构建使用全新目录 |
| ke-web | 353,509,175 | PowerShell 运行 `./scripts/build-ke-web.ps1` | 官方 SDK 压缩包及两个 .NET 10.0.14 运行时包。默认监听本机，未经隔离不要公开编程接口 |

全部直接输入共 256 个，去重合计 28,533,149,365 字节。这个数字不包含对话模型、地图 Range 流量、其他构建依赖、临时构建目录和成品副本。工具链更新后应重新计算。

## 地图字形制作中断时

制作端使用 Node.js 24 和 curl。默认在仓库下的 `.ke/staging/glyphs` 和 `.ke/assets-derived/glyphs` 制作。自选专用目录时每次使用相同的 `--staging` 与 `--output`。

首次完整运行可用 `node scripts/prepare-map-glyphs.mjs --resume`。如因关机或内存压力中断，保留生成目录。若还有 `prepare-glyphs.lock`，核对其中的进程号及实际命令，确认原任务已退出后将旧锁改名留存，再重复同一条命令。不要并发写同一批次。

续制只复用生成目录中与 `config/components.json` 字节数及 SHA-256 一致的正式区段，仍解析 PBF、检查字形与扩展汉字。清单将复用的段标为 `reusedVerifiedRange`，对应计时仅为本次复核时间。不采纳部分文件和未核实的旧清单。发现已有段不同会停止，请保留现场，检查版本或换一组新目录。已发布的旧批次请原样保存，给新生产器另开目录。

## 不可直接下载的三种输入

1. `repo` 的三个文件随 Git 提交。浙江边界是转换后的快照。MSYS2 数据库和签名是已锁定的同一批快照。其 URL 用于追溯，上游滚动更新后无法保证返回相同字节。
2. `range` 是 139,407,008,771 字节的全球底图，绝不能传给普通下载器。历史记录只保留上游公布的 BLAKE3，未校验整张底图。裁切浙江区域要使用专用脚本。累计范围请求预算为 1 GiB，初始已预留 88,279,012 字节。账本丢失应恢复原件，禁止以重新初始化清空已有消耗。若日期快照已撤下，应重做选版、边界核查和预算，不可悄悄改用最新底图。
3. `archive` 为重建 5 份网页原文提供 16 份历史正文与许可快照。上游 URL 用于溯源，字节数和 SHA-256 均指冻结的快照。详见[手册重建指南](CONTENT.md)。有完整旧手册目录时，可用 `python -B scripts/prepare-manuals.py --source OLD_DIRECTORY --destination .ke/work/manuals-full` 迁移 9 份白名单资料，再用 `--verify --destination .ke/work/manuals-full` 验收。严禁整目录拷入旧版速查卡及待审核页。

## Kiwix 配方来源与重建边界

`config/kiwix-crt-headers-closure/` 保存 15 份配方、元数据、许可及映射文本。此次按原始清单逐项核对 95,308 字节，保留原始字节及换行。历史临时目录中的 whitelist 不随原成品保留，现以同一组已校验文件生成独立 `publication-whitelist.json`，SHA-256 为 `76929559c8b148f6213910f7aca89f787e6f155312b665ed2322528dab8103e1`。这是新清单，旧临时目录的核验值仍独立保留。

- 两份 PKGBUILD 与 MSYS2 固定提交的 [CRT 配方](https://raw.githubusercontent.com/msys2/MINGW-packages/07f00a4d37082cdeaeefc366ff939b9975cf83fd/mingw-w64-crt/PKGBUILD)、[headers 配方](https://raw.githubusercontent.com/msys2/MINGW-packages/07f00a4d37082cdeaeefc366ff939b9975cf83fd/mingw-w64-headers/PKGBUILD) 逐字节一致。该提交的[许可原文](https://raw.githubusercontent.com/msys2/MINGW-packages/07f00a4d37082cdeaeefc366ff939b9975cf83fd/LICENSE)已一并保存。两份 .BUILDINFO 内的配方摘要分别匹配。
- 两份 .BUILDINFO、两份 .PKGINFO 与七份原始许可文件均重新读出已锁定的 MSYS2 包进行逐字节比对。完整上游源码包按清单另取，保留 Winpthreads 源包和签名。仅有配方文件不能满足所有成品分发义务。
- 61 份包或源码签名摘要来自历史发布记录，其余 27 份通过官方 HTTPS 签名 URL 补取并计算摘要。哈希核对与 GnuPG 验签应分别完成。打包时还要保留对应源码及许可，不得跳过嵌入资源和字体的授权复核。
- 旧版分发状态为 `distribution_blocked`。任何输入、脚本或样本通过校验，都不表示完整候选盘已获对外分发许可。

### 在实际成品里验证百科

先从盘外取到可信的主清单、分块清单摘要和工具，在接收设备完成[整盘复验](INTEGRITY.md)。以下是额外的功能测试。它从已验成品中读取固定中文 ZIM，检查清单身份、ZIM 长度和摘要记录，重新计算 Kiwix 目录下全部运行文件的哈希。它不再通读一遍 26.6 GB 的 ZIM。如果成品可能被替换、损坏或在两次检测间写过，请重新整盘复验。

在 Windows 制作端从源码根目录执行。此处提交的是 **release-manifest.json 的外部 SHA-256**。报告目录应在成品之外且未使用过。测试会在本机运行盘内程序，访问目录，搜索“计算机”，取回中文条目正文和配图，再核对服务退出情况。只在信任该版本和工具来源时运行。

```powershell
$bundle = Read-Host '已经验过的成品绝对路径'
$pin = Read-Host '事先保存的主清单 SHA-256'
$reports = Join-Path (Get-Location) '.ke/qa/wiki-a'
$options = '--verified-release',$bundle,'--release-sha256',$pin,'--reports',$reports
python -B scripts/validate-kiwix-zim.py @options --plan
python -B scripts/validate-kiwix-zim.py @options
```

检查退出码、`local_content_checks_passed`、`owned_loopback_only` 与 `owned_cleanup_passed`。本地报告含绝对路径及抽取的网页片段，不要提交或公开整份报告。一次查询成功并不能证明所有条目、搜索词或浏览器兼容。

2026 年 12 月 15 日在社区版样盘上实测，40 个运行文件和盘外主清单匹配，目录、首页、中文检索、《中国计算机学会计算机博物馆》正文、本地配图均返回 HTTP 200。服务只监听本机回环地址，退出后无残留监听。原件的 `License`、`Licence` 元数据请求均为 404。这两项无法据此确认传播条件。

## 从模块收据到组装配方

`scripts/ke_release.py` 的 `--modules` 选项使用下列分组。程序通过 `scripts/ke_components.py` 读取 `config/components.json` 的第 2 版规则及各模块实际构建收据，按文件冻结绝对来源路径、目标、字节数和 SHA-256。新配方只放在个人工作目录，不提交到 Git。

| 组装名 | 所需模块或输入 |
|---|---|
| web | ke-web |
| ocr | ocr、ke-web。统一使用 `assets-derived/ocr-v3`，与预览中已有的页面和许可输入逐项比对后去重 |
| maps | maps、glyphs、map-ui、ke-web |
| wiki | wiki、kiwix、ke-web、仓库中的内容来源记录。ZIM 直接读取 `.ke/assets`，只为组装时可跳过 wiki 的 seed |
| whisper | whisper 及缓存中的语音模型 |
| codex | codex |

手册由可信预览目录按[手册流程](CONTENT.md)加入，不作为额外组装参数。缺收据时配方标记未就绪。缺少文件、哈希不符、目录穿越或陌生收据项会中止。固定的依赖文件必须符合仓库锁定值，允许本机产生的文件仅限固定名单，按实际构建收据和现物复算。Web 需绑定本次源码和制作脚本，Whisper 需绑定两个制作脚本。旧机截图、审批和日志不会代替新构建证据。不要用旧版整盘或下载的未知收据冒充在受信任环境运行的生成脚本。

## 本地回归

```powershell
python -B tests/test_ke_catalog.py
python -B tests/test_ke_components.py
```

测试覆盖预算预检、精确续传、降级拒绝、损坏缓存保护、固定摘要、仓库输入、构建配方及非下载项隔离。使用本地模拟响应，无需联网。
