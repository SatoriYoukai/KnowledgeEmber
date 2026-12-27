# KE 公开输入取件封套

给没有源码仓库访问权限的接收者。拿到 ZIP 和从可信渠道单独取得的 SHA-256 后，即可通过 Python 3.10+ 标准库查看计划、取件、续传和复验。运行取件程序无需 Git、项目仓库或 GitHub 令牌。上游文件是否仍公开可用需在取件时确认。

## 制作端

在受信任的源码根目录执行。选择一个尚不存在的 ZIP 文件。

```powershell
python -B scripts/ke_pack.py --out .ke/KE-Fetch.zip
```

脚本离线读取[现有计划锁](PLAN.md)，输出整包 `bytes` 和 `sha256` 的 JSON。ZIP 不提交 Git，脚本不会上传文件。将 SHA-256 保存在包外，并通过接收者信任的独立渠道核对。制作时未联网，不能据此承诺上游可达。

v0.3 取件包仅含七项。`AGENTS.md` 说明顺序，`ke_fetch.py` 提供入口，`ke_catalog.py` 验缓存和串行取件，`ke_map_text.py` 提取与核验地图来源正文，`plans.json` 保存九种组合，`LICENSE-MIT.txt` 保留代码的完整版权和 MIT 许可，`SHA256SUMS` 登记其余六项。固定元数据、无压缩，未随附原件或二进制程序。

本轮离线重建的独立 Fetch 包仍为 194,229 B，展开 193,511 B。ZIP SHA-256 为 `623e0bb6fcafbe2b606dfab29e73bab186e40e87171680734ac01c3675342f22`，根表 SHA-256 为 `6392ecb8d3c08f4a516807101d035b68c152c077485b8a0c254142c65a6e31fe`。下文旧下载记录只对应当时版本。

## 接收端

**先核对整包摘要，再解压和运行任何脚本。** 例如在 PowerShell 中运行下列命令，将输出与另行取得的 64 位 SHA-256 十六进制值逐字比对。来源不明、摘要不符或没有可信比对值时先停止。

```powershell
Get-FileHash -LiteralPath .\KE-Fetch.zip -Algorithm SHA256
```

解压到全新、仅自己可写的目录。先阅读 `AGENTS.md`。主入口 `ke_fetch.py` 会在加载取件辅助模块前核对内部摘要。独立核对地图正文时另运行 `ke_map_text.py`。内部摘要可检出传输或存储损坏，不能代替独立取得的整包摘要。程序没有内置发布者签名。

### 从今天能核到的来源开始

**含地图的档位，先确认需要的是冻结正文还是历史网页。** 当前 OpenStreetMap 与 Natural Earth 页面已不能原样重现两份 HTML。保持旧锁不变。若目标是交付相同的四份来源文本，建议从以下路径开始。第一条只读。需要取件时按[冻结正文说明](MAP-TEXT.md)使用系统 curl，获取后复验。最后一条对其余直取件做预算，不立即取件。

```powershell
python -I -B ke_map_text.py plan
python -I -B ke_map_text.py fetch --out map-text --budget-bytes 400000
python -I -B ke_map_text.py verify --out map-text
python -I -B ke_fetch.py plan --capacity 128 --omit-map-pages --wiki-mirror kiwix --json
```

128 GB 这条路径预计直取 265 件、75,098,844,776 字节，四份 TXT 的网页响应再单列 400,000 字节预算。后续直取命令都沿用相同选择。`--omit-map-pages` 仅排除四份历史 HTML，保留制图工具及其许可证。不可与 `--id` 混用。直取结果中的 `map_text_verified=false` 表示该命令没有检查正文。另保存正文核对结果。32 GB 没有百科，省略镜像选项。8 GB 两个选项都省略。

`--wiki-mirror` 只接受 `kiwix` 或 `your`，对应 [Kiwix 发布的镜像](https://download.kiwix.org/zim/wikipedia/wikipedia_zh_all_maxi_2026-08.zim.mirrorlist)。仅改用同一份 2026-08 中文图文 ZIM 的固定 HTTPS 入口，长度、SHA-256、缓存文件名和续传检查不变。换源前先读计划。程序不在失败后自动换源。默认地址和历史计划保持可选。

### 先看选项

```powershell
python -I -B ke_fetch.py plan --capacity 128 --json
python -I -B ke_fetch.py plan --capacity 128 --profile legacy --module profile --json
python -I -B ke_fetch.py plan --capacity 8 --id cdc-132189 --json
```

默认组合按 8、32、64、128、256、512 GB 排列，依次为 `rescue`、`field`、`balanced`、`community`、`archive`、`archive`。128 GB 还可选 `balanced`、`legacy` 或 `archive`。

| 128 GB 组合 | 模型取舍 | 全部直取件数 | 空缓存字节 |
|---|---|---:|---:|
| balanced | 公共的小模型和 9B | 263 | 41,149,248,277 |
| legacy | 加 27B | 265 | 61,054,264,693 |
| community | 加 35B-A3B | 269 | 75,098,983,813 |
| archive | 同时保留 27B 与 35B-A3B | 271 | 95,004,000,229 |

- `--capacity` 必填。省略筛选条件会选中整档。查看所有选项可直接读包内 `AGENTS.md`。
- `--module` 按模块筛选，可同时列出多个模块，如 `--module ocr ke-web`。模型和运行器的模块名为 `profile`，与 `--profile legacy` 中的组合名用途不同。
- `--id` 按一个或多个资产编号筛选，与 `--module` 互斥。所选项须在当前组合内。筛选不会自动拉取依赖。
- `plan --json` 的 `downloads` 已按哈希去重，含 URL、字节、SHA-256 或 SHA-512、默认缓存名和 `uses`。共享同一摘要的两个 CUDA 依赖只计一次。只选其中一个编号时取该编号对应的来源。
- 计划只读。它会复算已有完整缓存文件的摘要，大文件可能需要较长时间。`download_bytes` 是总载荷，`remaining_bytes` 是匹配当前缓存和断点后本次预计新增的文件字节。完成续传后才校验整个文件。不能把已有的断点字节视为已通过校验。

### 批准预算后取件

下例仅取四份 PDF。先确认选择范围、可用空间和流量，逐条检查退出码。任一步失败即停。

```powershell
python -I -B ke_fetch.py plan --capacity 128 --module manuals --json
python -I -B ke_fetch.py fetch --capacity 128 --module manuals --budget-bytes 3239125
python -I -B ke_fetch.py verify --capacity 128 --module manuals
```

`fetch` 必须显式提供非负整数预算。它在发送请求前核对已有缓存、待取字节和可用空间。预算不足时不下载。预算只约束这次调用的新增响应载荷。协议成本、失败重试及多次调用仍应按实际流量管理。默认缓存位于解压根目录下的 `.ke/assets`，各命令均可传相同的 `--cache` 专用目录。自定义缓存时沿用 `cache` 的文件名，目录由参数决定。

来源须满足模块对应的 HTTPS 主机清单，拒绝包含凭据、查询串、路径穿越和整张底图的输入。重定向须保持 HTTPS。只用固定来源和指定的同版镜像，不接受任意 URL 或安装命令。下载时串行持锁写入 `.part`，续传要求正确的 HTTP 206 区间，长度与全量摘要符合后才转为 `.asset`。中断后先重新执行相同选择的 `plan`。保留损坏缓存或不一致的断点，另选全新目录复核。不要并发写入、绕过校验或更改摘要。

## 交付范围

只取普通下载项。地图模块包含工具和许可资料，未包含全球底图、地区裁切数据或 Range 账本。历史网页和许可快照、随原仓库提供的构建输入、编译环境及制盘程序均不包含在内。取件成功不能替代上游签名检查、授权复核、构建或运行验收。下载的程序、归档和模型都不会自动解包或执行。

制作端可运行 `python -B tests/test_ke_pack.py`。测试覆盖两个独立导出的字节一致性、脱离仓库运行、九种组合、选择过滤、预算不足、篡改拒绝、模拟断点续传及重新核对缓存，不从上游下载。

## 2026 年 12 月 15 日的实测记录

历史 v0.2 下载包为 192,531 B，整包 SHA-256 为 `f8ed7aa7c680f95d9af1d3c412e9fb9fe8bec213ae35315b869b3d406f730ed8`。更早的 176,119 B 版本没有镜像与文本选项，两版内的 `plans.json` 字节相同。

在独立目录测试了四份 PDF 的首次取件与全量复验，共 3,239,125 字节。另先取得 Qwen4 第一片的 262,144 字节再交给下载工具，续传 10,685,888 字节，整片 10,948,032 字节通过哈希校验。两组再次以零字节预算运行均复用已验缓存。新版独立 ZIP 从空目录取回四份正文及另两件制图输入，后两件共 17,843,767 字节。再次零预算复用、仓库端复读和预置成功。含地图的五档直取件清单与源码生成的对应计划完全一致。

### 所有组合合并后，能核到哪些字节

[逐件核查记录](../evaluation/inputs-20261215.json)按缓存摘要去重，每组只列首个资产编号。271 件共 95,004,000,229 字节，269 件有完整字节核验依据。按核验来源只计一次。

| 核验来源 | 件数 | 字节 |
|---|---:|---:|
| 独立包的串行取件函数，实际下载和整件复验 | 204 | 114,726,387 |
| 制图脚本同款 curl 取回 ODbL 原 HTML | 1 | 51,176 |
| 新版社区实物，按相同摘要匹配全量复验过的载荷 | 34 | 72,826,701,673 |
| 重新读取制作缓存或锁定的构建输入 | 28 | 2,157,445,250 |
| 重新读取旧 27B 及视觉文件，发布树与缓存是硬链接 | 2 | 19,905,016,416 |
| 未取得旧 HTML，只有交付文本匹配 | 2 | 59,327 |

这不代表从零重新下载了 95 GB。本轮另外对 69 项在线前缀与对应本地完整文件做了 4,096 字节对照，均匹配。包括 63 个只需另核本机既有文件的项目，其余 6 项接着实际下载了整件。默认百科入口当时转向一个返回 403 的站点。两处备选分别实取并验证了第 0 块和第 3,171 块，共 8,388,608 + 780,153 字节每站。其余分块的全量验证来自本机实物。抽样只证明对应区段，不能保证他人当天可以取到整件。未重新请求全球底图或改动传输账本。

---

## v0.3 升级：多镜像故障切换、ModelScope 直链与 `.meta4` 校验引擎

为彻底解决 v0.2 在国内网络环境下 `huggingface.co` / `download.kiwix.org` 单点主机名死锁的问题，v0.3 新增统一镜像与校验模块 [scripts/ke_mirrors.py](../scripts/ke_mirrors.py) 及自助装盘编排器 [scripts/ke_builder.py](../scripts/ke_builder.py)，并配套 `< 1 MiB` 零私有仓库依赖自举包（详见 [AGENT-START.md](../AGENT-START.md)）。

### 1. 国内加速与全球多镜像自动故障切换

- **GGUF 模型权重（换站后仍须匹配同一 SHA-256）**：
  - `--mirror-preset cn`（国内默认）：优先走 **ModelScope 魔搭直链** `https://modelscope.cn/models/<owner>/<repo>/resolve/master/<file>` → 自动回退 `https://hf-mirror.com/...` → 最终回退 `https://huggingface.co/...`。
  - `--mirror-preset global`：优先 HuggingFace 直链，ModelScope 与 `hf-mirror` 作为容错备选。
  - `--lan-mirror <URL>`：支持显式指定局域网缓存镜像前缀，优先级最高。
- **Kiwix ZIM 知识库（`.meta4` RFC 5854 驱动）**：
  - 58 个 ZIM 均列 Kiwix 入口、`.meta4` 与 FAU 备选。先以 HTTPS 获取元数据，按清单核对整件长度和 SHA-256。超时、解析失败和摘要冲突均中止。只有元数据给出可验证分片时才另做分片校验，以 `pieces_verified` 的实测值为准。
  - 其中 16 项配置 `https://dumps.wikimedia.org/kiwix/zim/` 回退地址。按清单分别为七个 Wikipedia 项（含两项医学百科）、Wikibooks、Wikiversity、Wiktionary、Wikisource、Wikivoyage、Borden、Appropedia、PhET、Gutenberg。地址只表示候选镜像，不能据此推断项目归属或实时可用性。其余 42 项无该回退。
  - **永久黑名单拦截（`blocked_sources`）**：校验器与下载器自动拒绝已 404 停运的清华 TUNA / 中科大 USTC / 北外 BFSU Kiwix 镜像，以及上游永久下架的 `wikiHow` ZIM。`config/v03-license-lock.json` 固定七档完整策略、全部四条禁源及规范化摘要，程序另保留最低禁源集合。候选排序、发出请求前及每次跳转都检查主机和路径。主机统一 IDNA、大小写、尾点和默认端口，拒绝用户信息和百分号主机。路径核对原文、解码与消除点段后的结果，拒绝歧义分隔符。删除、替换清单禁源或改写锁都会阻止规划和取件。
- **Archive.org 第三方公版托管镜像（`archive_org`）**：
  - 4 份美国陆军/海军公版手册（`us-army-fm-21-76`、`us-army-fm-4-25-11`、`us-navy-neets-mod01`、`us-navy-neets-mod02`）仅登记 `archive_org` 和历史 SHA-1、MD5 及长度，归入 Tier B 的 `manual_portal_only`。独立强摘要核准前禁止自动直取。84 项中 76 项能走自动直取，7 项只列手工入口，1 项须另走地区提取。

### 2. 安全校验、资产池命名与同卷硬链接

九区预设和自定义框默认均排除全国 OSM。取全国件必须在 `plan` 和对应的 `fetch` 两步都传 `--include-national-osm`。以浙江 128/16/8 为例，默认 A 轨直取 23 件，取完其中的 `devdocs-gnu-make` 后剩余 22 件。完整直取池 96,584,392,907 B，含元数据 96,615,850,202 B。A+B 轨直取 64 件，池 97,258,992,035 B，含元数据 97,372,242,394 B。没有直取件时省略取件步骤。以上数字只适用于 v0.3 Builder，独立 Fetch 包沿用前述清单。

- 公网仅 HTTPS。显式 `--lan-mirror` 可优先使用私网或回环 HTTP。`ke_builder.py fetch` 强制要求批准的正整数 `--max-bytes`。建议预算 `fetch_budget_bytes` 为池下载量加元数据上界，每份 `.meta4` 加 2,097,153 B，每份每日校验单加 4,097 B，均含探读余量。请求不使用系统代理。逐字节读取 HTTP 状态行和响应头，避免预读正文。随后在底层流按剩余额度限读并立即扣费，含元数据、错误响应、短读、续传重试及分块传输帧。跳转时关闭旧流，不为重定向排空正文。预算不含响应头、TLS 或网络层开销。余量耗尽即停，分块或重试可能需要另行核准预算。坏件用独占文件名分别隔离。Geofabrik 每日文件以当次 HTTPS 校验单绑定 MD5、实测长度和本地 SHA-256。另存 `pool_index_sha256`，下次复用该池或离线组装时传 `--pool-index-sha256`。仅有池内可改写的收据不能证明来源。
- **HTTP 206 幂等断点续传与算法前缀命名规则（`ke_mirrors.pool_filename`）**：所有下载先落入 `<pool>/.staging/<algo>-<digest>.part`，支持中断后精确续传并在全量校验通过后原子入池：
  - SHA-256 锁定资产以 **`<pool>/<sha256>.asset`** 存放；
  - 滚动地图按 `<pool>/md5-<32位十六进制>.asset` 存放，验收另核盘外收据中的 SHA-256 和实测长度。仅有历史 SHA-1、MD5 和字节长度的固定件不进入自动取件池。
- **同卷硬链接零拷贝**：通过 `ke_mirrors.link_or_copy_from_pool` 与 `ke_builder.py assemble` 将已校验的大文件（GGUF/ZIM）同卷硬链接到发布目录（前提：共享池验证后保持只读不可变；压缩包仍需按完整解压体积与池内原包双份核算）。
- 33 项 Tier A 中 31 项锁定 SHA-256，另两项为 Protomaps 区域提取及 Geofabrik 每日快照。51 项 Tier B 仅个人按清单选取。其中八项没有预先锁定的 SHA-256，含四个仅留手工入口的 PDF、三个只列人工入口的目录和一个 OSM.fr 省级滚动模板。滚动模板与 Geofabrik 同样需要独立保管收据摘要。`audit-license` 对照 84 项冻结身份与证据，不授予分发许可。

```powershell
# 生成 <1 MiB 独立自举种子包（本版 24 件共 894,995 B，无需私有仓库权限）
python -I -B scripts/ke_builder.py assemble-seed --out .ke/v03-seed --json

# 规划 128 GB 国内镜像方案（始终使用 --json --out 写纯 UTF-8，避免 PowerShell > 写出 UTF-16LE）
python -I -B scripts/ke_builder.py plan --disk-gb 128 --ram-gb 16 --vram-gb 8 --region 浙江 --mirror-preset cn --tier tier_a_only --json --out .ke/plan-128.json
python -I -B scripts/ke_builder.py fetch --plan .ke/plan-128.json --pool <SAME_VOLUME_POOL_DIR> --only-ids devdocs-gnu-make --max-bytes 2710807 --json
# 若空池只取 devdocs-gnu-make 一项，还缺 22 个直取件，另缺地图和宿主。这里只检查部分产物。
python -I -B scripts/ke_builder.py assemble --plan .ke/plan-128.json --pool <SAME_VOLUME_POOL_DIR> --out <RELEASE_DIR> --allow-partial --verify --json
```
