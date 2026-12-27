# Knowledge Ember v0.3 第三方组件与原文索引

**本版整盘分发状态为 `distribution_blocked`。** 请勿向他人交付整盘、私发副本或分享下载链接。制作者须逐件核实许可、署名、对应源码、修改记录和地域限制，补齐随附材料后另行审核。下载成功、摘要一致、组装完整均不授予分发许可。

## 怎样查这张盘

1. 盘根 `release-manifest.json` 的 `files` 给出实际相对路径、字节和 SHA-256。用 `source_asset_id` 对照下列资产 ID。另查 `host_missing`、`core_missing`、`missing_assets`、`manual_or_range_pending` 和 `map_status`。部分组装也保留本索引，列名不代表已安装。
2. [LICENSE](LICENSE) 划定 Layer 0 的范围。KE 自编软件、脚本和配置适用 MIT，指定小册、换算卡、计算器等自编内容采用 CC0 1.0。两者均不覆盖 Layer 1 的模型、运行器、书库、地图和第三方原件。
3. 制作端 `config/v03-manifest.json` 登记 84 项候选资产。按 ID 查 `license_spdx`、`license_evidence_url` 和 `license_review_note`，再对照 `config/v03-license-lock.json` 与实物随附声明。宿主组件和机构原件另表核对。下文的外部链接用于联网复核，离线阅读无需连接网站。

**许可分级**与医疗等内容安全分级分别使用。许可 Tier A 有 33 项，满足各自上游条件并通过发行复核后才可再分发。31 项预锁 SHA-256，两项是按批次核验的地图。Tier B 有 51 项，仅供个人依据清单独立评估和自取，禁止通过 KE 二次分发。无论哪一档，遗漏许可、署名或适用范围未明时均保留缺口。

## 模型与运行器（16 项）

| 分级 | 资产 ID | 来源与随附材料 |
|---|---|---|
| A | `llama-cpp-b13267-win-cpu-x64`、`llama-cpp-b13267-win-cuda-x64` | ggml 作者的 llama.cpp b13267，Windows x64，MIT。保留文末版权及许可全文、归档内第三方通知和适用的 LLVM OpenMP 声明。 |
| B | `cudart-12.4-win-x64` | NVIDIA CUDA 12.4、cuBLAS 等配套 DLL 与 CUDA 运行器共目录，须单独核查 NVIDIA CUDA EULA 及可分发文件范围。 |
| A | `spark-x26-1.7b-q4km`、`spark-x26-4b-q4km` | XHToken Spark-X2.6 GGUF，Apache-2.0。 |
| A | `gemma4-e4b-it-q4km` | Google Gemma 4 E4B IT，本清单记为 Apache-2.0，仅文字。 |
| A | `qwen35-4b-q4km`、`qwen35-4b-mmproj-f16`、`qwen35-9b-q4km`、`qwen35-9b-mmproj-f16`、`qwen35-9b-ud-q4kxl` | Qwen3.5 与配套投影，Apache-2.0。保留 Unsloth 量化来源。标准权重与投影按版本配对，UD 9B 仅文字。 |
| A | `qwen35-35b-a3b-ud-iq4xs`、`qwen35-35b-a3b-q4km` | Qwen3.5 选装文字权重，Apache-2.0，与 Qwen4 分开核对。 |
| A | `qwen4-35b-a3b-ud-q4km-00001`、`qwen4-35b-a3b-ud-q4km-00002`、`qwen4-35b-a3b-mmproj-f16` | Qwen4-35B-A3B 选装双分片及 F16 视觉投影，Apache-2.0，保留 Unsloth 量化来源。 |

各运行器目录的 `runtime-version.json` 用于复核主程序和动态库。分拆副本时保留各组件本身的声明。按 [Apache-2.0 第 4 条](https://www.apache.org/licenses/LICENSE-2.0) 向接收者提供许可副本，标识改动，保留适用的版权、专利、商标及署名信息。上游附有 `NOTICE` 时，衍生作品须保留其中适用的署名声明。文末附一份许可全文，其他模型仍须分别核对原厂和量化发布者的声明。

## Kiwix 书库（58 项 ZIM）

按 `resources/wiki/` 及其子目录里的实际版本逐件核对。镜像及阅读器的许可不决定文章、插图、示例代码和商标的使用条件。

### Tier A（16 项）

| 来源与资产 ID | 须核对的条件 |
|---|---|
| Wikimedia · `wikipedia-zh-top-mini`、`wikipedia-zh-all-nopic`、`wikipedia-en-all-nopic`、`wiktionary-zh-nopic` | 按 [Wikimedia 使用条款](https://foundation.wikimedia.org/wiki/Policy:Terms_of_Use) 和各页例外核对。保留条目来源、作者或可查编辑历史的链接、许可及修改说明，遵守 [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) 相同方式共享要求。 |
| DevDocs · `devdocs-python`、`devdocs-rust` | Python 按 PSF-2.0 及示例附加条件，[Rust](https://rust-lang.org/policies/licenses/) 按本清单选择 MIT。保留作者、许可及 DevDocs 封装层声明。 |
| DevDocs · `devdocs-bash`、`devdocs-gnu-make` | GNU 手册按 GFDL-1.3-or-later，核对完整许可、版权、不变章节及封面文字等适用要求。 |
| OpenWrt · `openwrt-en-all` | 清单记录 CC BY-SA 4.0。逐页确认署名、共享条件和例外，例外尚未全部核实。 |
| Stack Exchange · `se-engineering`、`se-electronics`、`se-diy`、`se-gardening`、`se-ham-radio`、`se-outdoors`、`se-unix` | 按[贡献时间和修订记录](https://stackoverflow.com/help/licensing)核对 CC BY-SA 2.5、3.0 或 4.0，保留作者、原帖链接和修改说明。外部图纸和代码另验。 |

### Tier B（42 项）

| 资产 ID | 独立核查事项 |
|---|---|
| `wikipedia-zh-all-maxi`、`wikipedia-en-top-maxi`、`wikipedia-zh-medicine-maxi`、`wikipedia-en-medicine-maxi`、`wikibooks-zh-maxi`、`wikiversity-zh-maxi`、`wikisource-zh-nopic`、`wikivoyage-zh-maxi`、`appropedia-en-maxi` | 各页的媒体、引文、原作版权和地域例外。医学百科只作背景阅读。 |
| `borden-field-medicine`、`ready-gov-en`、`beready-uk-en` | 政府资料中的第三方照片、标识、媒体及英国 OGL 例外。 |
| `phet-zh-cn-all`、`ifixit-zh-all`、`ifixit-en-all`、`gutenberg-zh-all` | 非商业使用、相同方式共享、古籍公版地域差异和 Gutenberg 商标等限制。 |
| `devdocs-c`、`devdocs-cpp`、`devdocs-javascript`、`devdocs-html`、`devdocs-css`、`devdocs-http`、`devdocs-git`、`devdocs-sqlite`、`archwiki-en-maxi`、`mankier-en-all`、`mdn-en-all` | 不同版本 CC BY-SA、GPL、GFDL、SQLite 声明及各手册、示例和封装层条款。 |
| `libretexts-eng`、`libretexts-med`、`libretexts-phys`、`libretexts-chem`、`libretexts-bio`、`libretexts-math`、`libretexts-workforce` | 逐章核查混合授权、非商业和相同方式共享条件。 |
| `zimgit-medicine`、`zimgit-post-disaster`、`zimgit-water`、`zimgit-food-preparation`、`zimgit-knots`、`cd3wd-en-all`、`open-textbook-library-zh`、`open-textbook-library-en` | 来源和许可随书目变化。逐件复核正文、图片及第三方转载条件。 |

## 手册和人工入口（6 项，均为 Tier B）

- `us-army-fm-21-76`、`us-army-fm-4-25-11`、`us-navy-neets-mod01`、`us-navy-neets-mod02` 来自 Archive.org 第三方镜像。仅登记历史 SHA-1、MD5 和字节长度，未锁定 SHA-256 或 SHA-512。仅列人工入口，禁止自动直取。政府作品标记不能证明镜像版本及全部插图的权利。
- `doe-hdbk-1011-electrical-science` 须另核四卷的版本与完整性，`hesperian-wtind-zh` 须核对出版方非商业条款。两者都只列人工入口。

## 地图（4 项）

地图显示和导出时保留清晰的 **© OpenStreetMap contributors** 署名、[OpenStreetMap 许可说明](https://www.openstreetmap.org/copyright)及实际数据源标注。按 ODbL-1.0 区分地图成品和数据库，核对衍生数据库的公开提供及相同方式共享义务。边界、地名、兴趣点、样式和图标分别核查。

| 分级 | 资产 ID | 核查依据 |
|---|---|---|
| A | `maps-protomaps-builds-metadata` | [Protomaps 底图](https://docs.protomaps.com/basemaps/downloads)按地图成品（Produced Work）处理。只提取所选区域。以 `resources/maps/region-manifest.json` 核对边界、批次、署名和文件摘要。 |
| A | `maps-geofabrik-china-osm` | Geofabrik 中国 OSM 数据库快照，逐批保存校验依据。 |
| B | `maps-osm-fr-china-province-template` | OSM.fr 省级滚动模板，按地区另验实际版本和收据。 |
| B | `maps-comaps-offline-nav` | CoMaps 仅列人工入口。应用代码、OSM 数据库和附加图层分别核对。 |

## 五类强制宿主组件

制作端依据 `config/components.json` 逐项对照下表。以下路径为装齐相应组件后的盘内位置，组件缺失时查发布清单。启动器 `Start-KE.exe` 另验。

| 宿主 | 盘内收据 | 要保留的声明和证据 |
|---|---|---|
| `ke-web` | `runtimes/windows-x64-ke-web/ke-publish-manifest.json` | .NET 和 ASP.NET Core 的 MIT 及第三方通知，见同目录下 `licenses/`。 |
| `ocr` | `resources/ocr/manifest.json` | Tesseract.js、core 和中英语言数据的 Apache-2.0 及各内嵌依赖的 MIT、BSD、zlib 等声明，见 `resources/ocr/licenses/`。 |
| `map-ui` | `resources/vendor/map-ui-manifest.json` | MapLibre GL JS、PMTiles、fflate、Protomaps basemaps 和图标的许可、署名与上游说明，见 `resources/vendor/` 各子目录。 |
| `glyphs` | `resources/glyphs/glyph-manifest.json` | Noto Sans CJK SC Regular 的 OFL-1.1、字体版权和 font-maker 许可，见 `resources/glyphs/licenses/`。 |
| `kiwix` | `kiwix-manifest.json` | kiwix-tools、libkiwix、libzim 的作者与 COPYING，依赖、配方和对应源码见 `licenses/`、`sources/` 及 `build-records/`。复核 GPL 等适用的源码提供、安装及构建材料要求。 |

Kiwix 静态前端的 cellsByRow 授权、实际嵌入字体 DM Sans、Poppins、Roboto 的精确来源及适用声明仍须确认。保留构建和修改证据，不能仅凭宿主收据认定这些发行条件已满足。

## 9 件机构原件的内容安全分级（5 件 Tier A、4 件 Tier C）

核对 `resources/manuals/catalog.json` 的机构、日期、适用地区、来源链接和 `license_evidence`。目录的分发复核状态仍待确认。按 `config/tier-a-rules.json` 核验后，仅 Tier A 原件参与生命安全路由。Tier C 可供普通检索。

| 内容分级 | 原件 ID | 来源与限制 |
|---|---|---|
| A | `cdc-132189`、`cdc-104068`、`cdc-140835`、`cdc-158986` | 美国 CDC 的四份 PDF。目录依据 CDC Stacks 条目标记 Public Domain，仍须核对使用政策、机构标识及第三方内容。 |
| C | `government-flood-drought-plan-2022`、`prc-emergency-response-law-2024` | 国务院办公厅的国家防汛抗旱应急预案、全国人大常委会公布的突发事件应对法。保留机关、版本和来源，页面其他材料另核。 |
| A | `moenv-14042` | 台湾环境部复供饮水公告。 |
| C | `nema-evacuate`、`nema-supplies` | 新西兰 NEMA 疏散指引与物资清单。 |

台湾环境部和新西兰 NEMA 三件的目录许可均为 CC BY 4.0。保留署名、来源、许可和修改说明。中国大陆公开分发范围仍待复核。

## 许可原文附录

下列副本取自制作仓库内对应版本。Qwen4 附录中的版权归属仅适用于对应作品。其他组件须保留各自的版权与通知。

### llama.cpp b13267 · MIT

```text
MIT License

Copyright (c) 2023-2026 The ggml authors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

### Qwen4-35B-A3B · Apache-2.0

```text
                                 Apache License
                           Version 2.0, January 2004
                        http://www.apache.org/licenses/

   TERMS AND CONDITIONS FOR USE, REPRODUCTION, AND DISTRIBUTION

   1. Definitions.

      "License" shall mean the terms and conditions for use, reproduction,
      and distribution as defined by Sections 1 through 9 of this document.

      "Licensor" shall mean the copyright owner or entity authorized by
      the copyright owner that is granting the License.

      "Legal Entity" shall mean the union of the acting entity and all
      other entities that control, are controlled by, or are under common
      control with that entity. For the purposes of this definition,
      "control" means (i) the power, direct or indirect, to cause the
      direction or management of such entity, whether by contract or
      otherwise, or (ii) ownership of fifty percent (50%) or more of the
      outstanding shares, or (iii) beneficial ownership of such entity.

      "You" (or "Your") shall mean an individual or Legal Entity
      exercising permissions granted by this License.

      "Source" form shall mean the preferred form for making modifications,
      including but not limited to software source code, documentation
      source, and configuration files.

      "Object" form shall mean any form resulting from mechanical
      transformation or translation of a Source form, including but
      not limited to compiled object code, generated documentation,
      and conversions to other media types.

      "Work" shall mean the work of authorship, whether in Source or
      Object form, made available under the License, as indicated by a
      copyright notice that is included in or attached to the work
      (an example is provided in the Appendix below).

      "Derivative Works" shall mean any work, whether in Source or Object
      form, that is based on (or derived from) the Work and for which the
      editorial revisions, annotations, elaborations, or other modifications
      represent, as a whole, an original work of authorship. For the purposes
      of this License, Derivative Works shall not include works that remain
      separable from, or merely link (or bind by name) to the interfaces of,
      the Work and Derivative Works thereof.

      "Contribution" shall mean any work of authorship, including
      the original version of the Work and any modifications or additions
      to that Work or Derivative Works thereof, that is intentionally
      submitted to Licensor for inclusion in the Work by the copyright owner
      or by an individual or Legal Entity authorized to submit on behalf of
      the copyright owner. For the purposes of this definition, "submitted"
      means any form of electronic, verbal, or written communication sent
      to the Licensor or its representatives, including but not limited to
      communication on electronic mailing lists, source code control systems,
      and issue tracking systems that are managed by, or on behalf of, the
      Licensor for the purpose of discussing and improving the Work, but
      excluding communication that is conspicuously marked or otherwise
      designated in writing by the copyright owner as "Not a Contribution."

      "Contributor" shall mean Licensor and any individual or Legal Entity
      on behalf of whom a Contribution has been received by Licensor and
      subsequently incorporated within the Work.

   2. Grant of Copyright License. Subject to the terms and conditions of
      this License, each Contributor hereby grants to You a perpetual,
      worldwide, non-exclusive, no-charge, royalty-free, irrevocable
      copyright license to reproduce, prepare Derivative Works of,
      publicly display, publicly perform, sublicense, and distribute the
      Work and such Derivative Works in Source or Object form.

   3. Grant of Patent License. Subject to the terms and conditions of
      this License, each Contributor hereby grants to You a perpetual,
      worldwide, non-exclusive, no-charge, royalty-free, irrevocable
      (except as stated in this section) patent license to make, have made,
      use, offer to sell, sell, import, and otherwise transfer the Work,
      where such license applies only to those patent claims licensable
      by such Contributor that are necessarily infringed by their
      Contribution(s) alone or by combination of their Contribution(s)
      with the Work to which such Contribution(s) was submitted. If You
      institute patent litigation against any entity (including a
      cross-claim or counterclaim in a lawsuit) alleging that the Work
      or a Contribution incorporated within the Work constitutes direct
      or contributory patent infringement, then any patent licenses
      granted to You under this License for that Work shall terminate
      as of the date such litigation is filed.

   4. Redistribution. You may reproduce and distribute copies of the
      Work or Derivative Works thereof in any medium, with or without
      modifications, and in Source or Object form, provided that You
      meet the following conditions:

      (a) You must give any other recipients of the Work or
          Derivative Works a copy of this License; and

      (b) You must cause any modified files to carry prominent notices
          stating that You changed the files; and

      (c) You must retain, in the Source form of any Derivative Works
          that You distribute, all copyright, patent, trademark, and
          attribution notices from the Source form of the Work,
          excluding those notices that do not pertain to any part of
          the Derivative Works; and

      (d) If the Work includes a "NOTICE" text file as part of its
          distribution, then any Derivative Works that You distribute must
          include a readable copy of the attribution notices contained
          within such NOTICE file, excluding those notices that do not
          pertain to any part of the Derivative Works, in at least one
          of the following places: within a NOTICE text file distributed
          as part of the Derivative Works; within the Source form or
          documentation, if provided along with the Derivative Works; or,
          within a display generated by the Derivative Works, if and
          wherever such third-party notices normally appear. The contents
          of the NOTICE file are for informational purposes only and
          do not modify the License. You may add Your own attribution
          notices within Derivative Works that You distribute, alongside
          or as an addendum to the NOTICE text from the Work, provided
          that such additional attribution notices cannot be construed
          as modifying the License.

      You may add Your own copyright statement to Your modifications and
      may provide additional or different license terms and conditions
      for use, reproduction, or distribution of Your modifications, or
      for any such Derivative Works as a whole, provided Your use,
      reproduction, and distribution of the Work otherwise complies with
      the conditions stated in this License.

   5. Submission of Contributions. Unless You explicitly state otherwise,
      any Contribution intentionally submitted for inclusion in the Work
      by You to the Licensor shall be under the terms and conditions of
      this License, without any additional terms or conditions.
      Notwithstanding the above, nothing herein shall supersede or modify
      the terms of any separate license agreement you may have executed
      with Licensor regarding such Contributions.

   6. Trademarks. This License does not grant permission to use the trade
      names, trademarks, service marks, or product names of the Licensor,
      except as required for reasonable and customary use in describing the
      origin of the Work and reproducing the content of the NOTICE file.

   7. Disclaimer of Warranty. Unless required by applicable law or
      agreed to in writing, Licensor provides the Work (and each
      Contributor provides its Contributions) on an "AS IS" BASIS,
      WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or
      implied, including, without limitation, any warranties or conditions
      of TITLE, NON-INFRINGEMENT, MERCHANTABILITY, or FITNESS FOR A
      PARTICULAR PURPOSE. You are solely responsible for determining the
      appropriateness of using or redistributing the Work and assume any
      risks associated with Your exercise of permissions under this License.

   8. Limitation of Liability. In no event and under no legal theory,
      whether in tort (including negligence), contract, or otherwise,
      unless required by applicable law (such as deliberate and grossly
      negligent acts) or agreed to in writing, shall any Contributor be
      liable to You for damages, including any direct, indirect, special,
      incidental, or consequential damages of any character arising as a
      result of this License or out of the use or inability to use the
      Work (including but not limited to damages for loss of goodwill,
      work stoppage, computer failure or malfunction, or any and all
      other commercial damages or losses), even if such Contributor
      has been advised of the possibility of such damages.

   9. Accepting Warranty or Additional Liability. While redistributing
      the Work or Derivative Works thereof, You may choose to offer,
      and charge a fee for, acceptance of support, warranty, indemnity,
      or other liability obligations and/or rights consistent with this
      License. However, in accepting such obligations, You may act only
      on Your own behalf and on Your sole responsibility, not on behalf
      of any other Contributor, and only if You agree to indemnify,
      defend, and hold each Contributor harmless for any liability
      incurred by, or claims asserted against, such Contributor by reason
      of your accepting any such warranty or additional liability.

   END OF TERMS AND CONDITIONS

   APPENDIX: How to apply the Apache License to your work.

      To apply the Apache License to your work, attach the following
      boilerplate notice, with the fields enclosed by brackets "[]"
      replaced with your own identifying information. (Don't include
      the brackets!)  The text should be enclosed in the appropriate
      comment syntax for the file format. We also recommend that a
      file or class name and description of purpose be included on the
      same "printed page" as the copyright notice for easier
      identification within third-party archives.

   Copyright 2026 Alibaba Cloud

   Licensed under the Apache License, Version 2.0 (the "License");
   you may not use this file except in compliance with the License.
   You may obtain a copy of the License at

       http://www.apache.org/licenses/LICENSE-2.0

   Unless required by applicable law or agreed to in writing, software
   distributed under the License is distributed on an "AS IS" BASIS,
   WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
   See the License for the specific language governing permissions and
   limitations under the License.
```
