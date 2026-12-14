# 第三方组件与原文索引

本索引对应 KE 本轮 Windows x64 本机私有工程候选，`release_label` 为 `v0.2-private-candidate`，`distribution_status` 为 `distribution_blocked`。对外交付门禁保持关闭，范围涵盖向第三方私发与共享链接。实际装入的文件、字节数和 SHA-256 以逐盘发布清单及各模块清单为准。许可证原文、版权和随附声明按组件保留，模块验收与发行范围分别记录。

## 模型与推理运行器

| 组件 | 固定内容与条款 | 随盘记录 |
|---|---|---|
| llama.cpp `b12211` | Windows CPU 与 CUDA 12.4 运行器采用 MIT。随附 LLVM OpenMP 使用其归档内的许可证与例外条款 | [MIT 原文](licenses/llama.cpp-b12211/LICENSE) · [LLVM OpenMP 声明](licenses/llama.cpp-b12211/LICENSE-LLVM-OpenMP) |
| Spark-X2.6-1.7B、4B | 原厂 GGUF 的 `Q4_K_M`，采用 Apache-2.0 | [1.7B 许可](licenses/spark-1.7b/LICENSE) · [4B 许可](licenses/spark-4b/LICENSE) |
| Qwen3.5-9B、Qwen3.8-27B | 9B GGUF 来自 Unsloth，27B GGUF 来自 ggml-org。视觉投影与各自权重锁定同一提交，原厂模型采用 Apache-2.0 | [9B 许可](licenses/qwen-9b/LICENSE) · [27B 许可](licenses/qwen-27b/LICENSE) |
| Qwen4-35B-A3B | Apache-2.0，ggml-org 三片 Q4_K_M 与同提交 Q8_0 视觉权重。新档独立选装 | [原厂许可](licenses/qwen4-35b-a3b/LICENSE) · [核验记录](licenses/qwen4-license-checks.json) |
| llama.cpp b13267 | CPU 与 CUDA 12.4，含 LLVM OpenMP | [MIT](licenses/llama.cpp-b13267/LICENSE) · [OpenMP](licenses/llama.cpp-b13267/LICENSE-LLVM-OpenMP) |
| NVIDIA CUDA 12.4 可分发库 | 适用 NVIDIA CUDA EULA 及其中可分发组件条款。最终装入的 DLL 与归档观察记录逐项核对 | [完整 EULA](licenses/cuda-12.4/EULA.html) |

各档可独立选装。旧档的[许可来源](licenses/SOURCES.json)和本盘实际选中的[下载清单](assets.json)分别保留。CUDA 声明采用本轮保存的[离线版](licenses/cuda-12.4/EULA.html)。

## 中文 OCR

当前 OCR 模块使用 Tesseract.js `7.0.0`、tesseract.js-core `7.0.0`，以及提交 `806cd9adc8c6e8abc11c782db1818c990576bebc` 的 `4.0.0_best_int` 中英双语数据。五个界面文件采用本轮历史返回修复版本，引擎、语言数据和许可沿用已核验资源。完整模块清单覆盖 54 个文件，记录各文件字节数、SHA-256、上游版本和许可。核心和语言数据采用 Apache-2.0。[OCR 模块清单](resources/ocr/manifest.json) · [上游输入与许可来源](resources/ocr/licenses/UPSTREAM_INPUTS.json)

已归档 Tesseract.js、core、tessdata 原文及打包依赖的逐件声明，包括 MIT、BSD、Apache、zlib、libjpeg 和 OpenLibm 等条款。具体适用范围按模块清单中的文件与来源核对。[Tesseract.js 许可](resources/ocr/licenses/tesseract-js-LICENSE.txt) · [core 许可](resources/ocr/licenses/tesseract-core-LICENSE.txt) · [语言数据许可](resources/ocr/licenses/tessdata-LICENSE.txt) · [core 内嵌 Tesseract 许可](resources/ocr/licenses/core-tesseract-2a9c1c49c360-LICENSE.txt)

## 地图前端与字体

| 组件 | 固定版本与条款 | 随盘原文 |
|---|---|---|
| MapLibre GL JS | `6.17.0`，BSD-3-Clause。主模块、共享模块、Worker 和 CSS 按同一版本组装 | [许可证](resources/vendor/maplibre/LICENSE.txt) |
| PMTiles JavaScript | `4.5.0`，包中记录 BSD-3-Clause 与 MIT。其打包依赖 fflate `0.8.2` 采用 MIT | [PMTiles 许可](resources/vendor/pmtiles/LICENSE) · [fflate 许可](resources/vendor/pmtiles/fflate-LICENSE) |
| Protomaps basemaps | 制作端使用 `5.7.2` 生成随盘中文样式，保留软件及样式的上游说明 | [许可证](resources/vendor/basemaps/LICENSE.md) · [上游说明](resources/vendor/basemaps/UPSTREAM-README.md) |
| Protomaps sprites | 固定 `basemaps-assets` 提交 `028c18f713baecad011301ff7a69acc39bcc2ae7` 的 v4 图标，源自 MIT 许可图标 | [图标许可](resources/vendor/sprites/LICENSE.md) · [上游说明](resources/vendor/sprites/UPSTREAM-README.md) |
| Noto Sans CJK SC Regular PBF | 字体提交 `f8d157532fbfaeda587e826d4cd5b21a49186f7c`，OFL-1.1。制作端通过固定 MapLibre font-maker JS/WASM 生成，随盘字体栈为 `NotoSansCJKsc-Regular` | [OFL 原文](resources/glyphs/licenses/OFL-1.1.txt) · [字体版权](resources/glyphs/licenses/FONT-COPYRIGHT.txt) · [font-maker 许可](resources/glyphs/licenses/font-maker-LICENSE.txt) |

前端清单记录 npm 原包、固定提交、样式和图标的来源与摘要。MapLibre `6.17.0` 的共享模块为上游零字节文件，随主模块和 Worker 一并保留。字形清单记录实际 JS/WASM、字体及每个 PBF 的摘要，本批包含 BMP 的 256 个区段及追加的 `181248–181503` 区段，共 257 个 PBF。[前端模块清单](resources/vendor/map-ui-manifest.json) · [字形清单](resources/glyphs/glyph-manifest.json)

追加区段包含 U+2C488、U+2C494、U+2C497 三个字形，依据独立字体与浏览器探针纳入。生产 PMTiles/MVT 中“干𬒗镇”的显示已在 Kestrel 集成包检查，GeoJSON 非 BMP 查询值差异保留在该批次诊断中。批次记录给出这次验证的范围及证据摘要。[非 BMP 追加批次](resources/glyphs/batches/nonbmp-181248-181503/batch.json)

浙江地区包由 `go-pmtiles 1.31.2` 按省界提取 Protomaps `20261109.pmtiles`，缩放级别为 0–15。地区、源标识、边界快照和成品 SHA-256 由地图清单冻结，随盘保留地图、边界、署名、许可和制作证据的 11 项白名单文件。[地图模块清单](resources/maps/manifest.json) · [署名与来源](resources/maps/ATTRIBUTION.txt) · [OpenStreetMap 说明](resources/maps/SOURCE-OpenStreetMap-copyright.txt) · [Protomaps 说明](resources/maps/SOURCE-Protomaps.txt)

地图数据、边界和制作工具的具体条款分别保存在对应原文中。[ODbL 1.0](resources/maps/LICENSE-ODbL.txt) · [Natural Earth 条款](resources/maps/LICENSE-NaturalEarth-terms.txt) · [go-pmtiles 许可](resources/maps/LICENSE-go-pmtiles.txt)

## ke-web 自包含运行环境

ke-web 使用 `.NET 10.0.14`、`win-x64` 自包含目录发布。运行环境和 ASP.NET Core 的 MIT 原文、第三方声明及其固定 NuGet 来源已归档。制作端 SDK 为 `10.0.403`，SDK 和构建缓存保存在制作端暂存区。[发布清单](runtimes/windows-x64-ke-web/ke-publish-manifest.json) · [运行环境许可来源](runtimes/windows-x64-ke-web/licenses/SOURCES.json) · [.NET 许可](runtimes/windows-x64-ke-web/licenses/microsoft.netcore.app.runtime.win-x64-LICENSE.TXT) · [.NET 第三方声明](runtimes/windows-x64-ke-web/licenses/microsoft.netcore.app.runtime.win-x64-THIRD-PARTY-NOTICES.TXT) · [ASP.NET Core 许可](runtimes/windows-x64-ke-web/licenses/microsoft.aspnetcore.app.runtime.win-x64-LICENSE.TXT) · [ASP.NET Core 第三方声明](runtimes/windows-x64-ke-web/licenses/microsoft.aspnetcore.app.runtime.win-x64-THIRD-PARTY-NOTICES.TXT)

## 中文维基与 Kiwix

本轮中文知识库为 `wikipedia_zh_all_maxi_2026-08.zim`，来源记录固定其字节数、完整 SHA-256、归档日期和上游完整性材料。原条目、媒体、作者署名、版本来源及许可说明随 ZIM 保留，具体内容权利按各条目和媒体页核对。[内容来源清单](licenses/wiki/content-manifest.json) · [CC BY-SA 4.0 原文](licenses/wiki/CC-BY-SA-4.0-legalcode.txt)

内容来源清单中的条款观察限定于一篇实际读取的文章，其页脚列出 CC BY-SA 4.0 与例外提示，并提示媒体可能适用额外条款。归档内各项内容按自身署名与条款记录处理。

Kiwix tools `3.8.2` 采用本轮原生 Windows x64 UCRT64 构建。最终白名单包含 40 个运行 EXE/DLL，以及归档源码、配方、补丁、构建记录、许可材料和静态前端补充证据，共 429 项。模块清单位于成品根目录，逐个二进制绑定对应 `source_id`、源码摘要和依赖文件，记录实际选用的 33 个原生包及其 28 份精确源码归档。[Kiwix 模块清单](kiwix-manifest.json)

| 内容 | 随盘原文与来源记录 |
|---|---|
| kiwix-tools `3.8.2` | [COPYING](licenses/upstream/kiwix-tools-3.8.2/COPYING) · [作者](licenses/upstream/kiwix-tools-3.8.2/AUTHORS) |
| libkiwix `14.2.0` | [COPYING](licenses/upstream/libkiwix-windows/COPYING) · [作者](licenses/upstream/libkiwix-windows/AUTHORS) |
| libzim `9.5.0` | [COPYING](licenses/upstream/libzim-9.5.0/COPYING) · [作者](licenses/upstream/libzim-9.5.0/AUTHORS) |
| docopt 与 Mustache | [docopt MIT](licenses/upstream/docopt-prepared/LICENSE-MIT) · [docopt Boost](licenses/upstream/docopt-prepared/LICENSE-Boost-1.0) · [Mustache 许可](licenses/upstream/mustache-4.1/LICENSE) |
| 原生依赖与运行库 | [实际许可与署名清单](build-records/licenses/final-license-inventory.json) · [补充原始通知提取记录](build-records/licenses/native-original-notices.json) |
| CRT 与 headers | [独立配方与共用源码映射](sources/msys2/crt-headers-closure/mapping.json) |
| 制作与安装 | [冻结制作脚本](build-scripts/scripts/prepare-kiwix-ucrt64.py) · [制作入口、成品布局与验证范围](build-records/acceptance/KIWIX_UCRT64_BUILD.md) |

源码保存在根下 `sources/`，构建与安装脚本保存在 `build-scripts/`，原许可和署名保存在 `licenses/`，实际构建、链接和核对记录保存在 `build-records/`。原生依赖的逐件材料由模块清单和许可清单关联，原始源码归档与其通知一并保留。

本轮受限 PATH 下的运行检查及实际中文 ZIM 首页、词条、图片、全文检索和回环服务清理已记录。干净普通用户环境与真实断网整包验收继续按发布验收项记录。[实际中文 ZIM 验证](build-records/acceptance/kiwix-3.8.2-zim.json)

### Kiwix 静态前端与发行核对

静态资源补充清单关联实际嵌入内容、固定来源、许可原文和拼接差异，材料按成品根目录的相对路径解析。[来源与声明证据](build-records/static-resources/SOURCE_AND_NOTICE_PROOF.json) · [补充声明](licenses/upstream/kiwix-static-resources/NOTICE.txt)

| 内容 | 随盘来源、原文与差异 |
|---|---|
| autoComplete.js `10.2.6` | [Apache-2.0 原文](licenses/upstream/kiwix-static-resources/autocomplete/LICENSE-APACHE-2.0.txt)，可读源码随[完整 libkiwix 源码](sources/upstream/libkiwix-14.2.0.tar.gz)保留 |
| Mustache.js `4.2.0` | [固定 ES 模块源码](sources/upstream/kiwix-static-resources/mustache-js/mustache.esm.js) · [MIT 原文](licenses/upstream/kiwix-static-resources/mustache-js/LICENSE-MIT.txt) |
| Isotope `3.0.6` 与七项依赖 | [固定完整源码](sources/upstream/kiwix-static-resources/isotope/isotope-3.0.6-ad008079.tar.gz) · [GPL-3.0 原文](licenses/upstream/kiwix-static-resources/licenses/GPL-3.0.txt) · [依赖所引用的作者 MIT 原文](licenses/upstream/kiwix-static-resources/licenses/David-DeSandro-MIT.txt)。七项同版依赖源码、原 README 与来源元数据由补充清单逐件关联 |
| cellsByRow `1.1.4` 附加段 | [固定来源归档](sources/upstream/kiwix-static-resources/review-only/cells-by-row-1.1.4-f3f4fe96.tar.gz) · [官方源码副本](build-records/static-resources/review-only/official-cells-by-row-1.1.4.js) · [实际附加段](build-records/static-resources/review-only/actual-cells-by-row-suffix.js) · [拼接格式差异](build-records/static-resources/review-only/cells-source-formatting.diff) |
| DM Sans、Poppins、Roboto 实际字体 | [实际名称、版本与哈希](build-records/static-resources/evidence/actual-inventory.json) · [内嵌字段与声明](licenses/upstream/kiwix-static-resources/fonts/NOTICE.txt) · [同版候选核对记录](build-records/static-resources/fonts/receipt/font-notices-evidence.json) · [DM Sans OFL](licenses/upstream/kiwix-static-resources/fonts/DMSans-OFL.txt) · [Poppins OFL](licenses/upstream/kiwix-static-resources/fonts/Poppins-OFL.txt) · [Roboto 许可](licenses/upstream/kiwix-static-resources/fonts/Roboto-LICENSE.txt) |

发行核对保留以下三项边界。

- **cellsByRow `1.1.4` 的明确授权待证，属于发行硬门槛。** 覆盖附加段的授权证据须经确认后，方可对外分发。该门槛同时适用于第三方私发和共享链接。
- **三份实际 TTF 的精确构建来源及适用声明待复核。** 实际文件的哈希、内嵌版权与许可字段、同版上游候选及字节差异均按证据保留，发行审查须确认所附许可与署名适用于实际嵌入字体。
- **压缩器版本、参数与同 SHA 重现状态单列待证。** 该重现状态作为单列工程记录，发行所需的来源核对以实际产物、对应源码、拼接改动和构建脚本之间的可复核关联为准。

## 录音转写

本轮已冻结 whisper.cpp `v1.9.5`、源码提交 `d1be6fde11ac6e0407606b4e42fe72d34add8037` 的 Windows x64 CPU 静态构建，运行入口为 `runtimes/windows-x64-whisper/whisper-cli.exe`。多语言模型采用固定提交 `90a64d80ea254cf67575b41a5971f972c79f7b45` 的 `ggml-small.bin`。随盘白名单含运行器、10 项许可或上游声明材料及模块清单。清单记录构建来源、x86-64 指令基线、PE 导入审计和制作机合成录音验证，干净 Windows 断网验收单独记录。[转写模块清单](licenses/whisper/manifest.json)

| 内容 | 随盘原文与声明 |
|---|---|
| whisper.cpp 与 GGML | [whisper.cpp MIT](licenses/whisper/WHISPER-MIT.txt) · [GGML MIT](licenses/whisper/GGML-MIT.txt) |
| Whisper 模型 | [OpenAI Whisper 许可](licenses/whisper/OPENAI-WHISPER-LICENSE.txt) · [模型卡](licenses/whisper/MODEL-CARD.md) · [固定模型 LFS 指针](licenses/whisper/MODEL-LFS.txt) |
| 静态运行库 | [GCC 条款](licenses/whisper/COPYING.GCC.txt) · [GCC Runtime Library Exception](licenses/whisper/COPYING.RUNTIME) · [MinGW-w64 运行库声明](licenses/whisper/COPYING.MinGW-w64-runtime.txt) |
| 内嵌音频组件 | [miniaudio 随附声明](licenses/whisper/third-party/miniaudio.h) · [stb_vorbis 随附声明](licenses/whisper/third-party/stb_vorbis.c) |

## 应急原文（选装）

只收录通过来源与文件校验的原文。以 resources/manuals/catalog.json 和该目录的来源说明为准。海外和地区资料的适用前提需逐件确认。旧手册编写稿已撤下。

## 离线编程引擎与 Codex CLI

KE 随盘提供双档位离线编程能力：内置轻量工作台与 CLI（`KnowledgeEmber.Coding` 于 `ke-web.exe`）适配 1.7B / 4B / 9B / 27B 及纯 CPU 环境；高配档另行捆绑开放源码的 OpenAI Codex CLI `rust-v0.169.0`（Apache-2.0 许可）。Codex 二进制、依赖运行库许可声明、完整对应源码归档及模块清单全部随盘保留，配置与临时工作目录强制留在盘内 `user/codex-home` 与 `work/codex-temp`。[Codex 模块清单](codex-manifest.json) · [Codex 许可证](licenses/upstream/codex/LICENSE) · [Codex 声明](licenses/upstream/codex/NOTICE) · [Codex 上游源码归档](sources/codex/codex-rust-v0.169.0.tar.gz)
