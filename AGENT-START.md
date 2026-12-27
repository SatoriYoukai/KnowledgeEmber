# KnowledgeEmber v0.3 自助制盘

先独立核对收到的脚本和校验表摘要。以下六步在可信源码根目录操作。独立 Agent 目录中的脚本位于根目录，运行时去掉 `scripts/`。Python 3.10+ 标准库可完成规划、取件、校验和生成静态检索页。实际制图要有外部 `pmtiles` CLI。完整宿主组装还需制作端的源码、组件及原件。计划不授权下载、对外发布或写入旧盘。

## 1. 离线审计

```powershell
python -I -B scripts/ke_builder.py audit-license --json
```

核对 `LICENSE`、`THIRD-PARTY.md`、`config/v03-license-lock.json` 和 84 项资产。七档完整策略和四条永久禁源同时受许可锁和程序基线约束。Layer 0 含自有 MIT 代码及 CC0 小册。Tier A 共 33 项，其中 31 项锁定 SHA-256，两项为地图专用流程。Tier B 共 51 项，只有显式选 `include_tier_b` 才进入候选，限个人按许可取得。手工门户只列缺项。许可审计不能代替分发批准。

## 2. 离线规划

```powershell
python -I -B scripts/ke_builder.py plan --disk-gb 128 --ram-gb 16 --vram-gb 0 --region 浙江 --tier tier_a_only --json --out plan.json
python -I -B scripts/ke_builder.py plan --disk-gb 32 --ram-gb 8 --vram-gb 4 --name "Bay Area" --bbox=-122.5,37.7,-122.3,37.8 --json --out west.json
```

检查退出码再读 JSON。使用 `--json --out` 避免 PowerShell 重定向编码差异。执行自动化优先读 `steps[].argv`，展示命令另有 POSIX `command` 与 `powershell`。自定框必须同时提供名称，坐标保留七位小数后仍要有正宽度和高度。九个省市预设和自定框均默认排除全国 OSM。确需全国件时，须在 `plan` 和取该件的 `fetch` 两步显式加 `--include-national-osm`，重新审核选件与预算。该选项至少需要 32 GB 盘、4 GB RAM 和足够的剩余空间。上面的 Bay Area 计划中 `china_osm_selected=false`，如需完整路网须另核对应区域的数据与许可。九个预设见 [地区表](config/maps/regions.json)。只有完全省略地区和边界才默认浙江。

标称容量按十进制 GB 填写，预估可用 96.5%，另留恢复空间。先扣五类宿主固定 576,812,123 B 和随盘及生成文件上限 81 MiB，再选资产。`capacity.planned_total_bytes` 已含两者，另加恢复预留不得超过 `usable_bytes`。分别核对 `capacity`、`maker_storage` 内的池下载量、解压量、成品与临时峰值。规划按不可变同卷硬链接和跨卷复制分别估算。32–256 GB 默认盘同时限制模型及运行器占可用空间、计划载荷和直取展开量的比例不超过 25%。人工门户和地图提取不计入直取分母。4 GB 应急盘仅限模型与运行器占可用空间 ≤50%，1 GB 纯种子档无模型和直取件。

`--include-addon-35b` 要求盘至少 128 GB。RAM 至少 48 GB 并有 CPU 运行器，或 RAM 至少 8 GB、VRAM 至少 48 GB 且有 CUDA 运行器和 cudart，才记为具备运行条件。`carry_only_unverified_on_host` 表示只能携带。实机另验。UD 9B 只用文字。启动器读取制盘回执的逐模型上下文与 KV 配置，并按可用内存降档。

## 3. 经授权取件

```powershell
python -I -B scripts/ke_builder.py fetch --plan plan.json --pool pool --mirror-preset cn --max-bytes <APPROVED_BYTE_BUDGET> --json
```

将预算占位符替换为批准的正整数字节数，缺失或非正值退出 2。没有直取件时省略取件步骤。有直取件时，`fetch` 步骤带入 `maker_storage.fetch_budget_bytes`，即直取池预算加元数据余量，执行前仍须单独核准。可用 `--only-ids` 限定单件。严守总预算，响应头后实读的字节均计费，包括分块传输帧、失败、续传和元数据。公网只允许 HTTPS。`--mirror-preset global` 调整顺序。显式 `--lan-mirror` 支持可信私网或回环 HTTP，载荷优先尝试该镜像，元数据仍走上游 HTTPS。

58 个 ZIM 用 Kiwix 元数据核对整件锁，16 个有 dumps.wikimedia.org 备选，含 Borden、Appropedia、PhET 与 Gutenberg。`.meta4` 探测失败即停。仅在有可验证分片时执行分片校验，以 `pieces_verified` 为准。四份 Tier B 托管 PDF 仅登记历史 SHA-1、MD5 和字节长度，未锁定 SHA-256 或 SHA-512。只列手工入口，补齐独立强摘要前不自动取件。Geofabrik 取件时读当前校验单，锁定当次 MD5、实测长度及 SHA-256。将返回的 `pool_index_sha256` 存于池外，复用每日快照池时在后续取件和组装命令传 `--pool-index-sha256`。拒绝越界、链接、未知来源或清单身份不符的记录。

## 4. 单独制作 WGS-84 地图

```powershell
python -I -B scripts/prepare-region-map.py --region zhejiang --maxzoom 14 --output-dir region-map --dry-run
python -I -B scripts/prepare-region-map.py --region zhejiang --maxzoom 14 --output-dir region-map
```

第一条只预估。核对 1 GiB 累计 Range 预算，取得授权并准备可信 `pmtiles` 后再运行第二条。按计划给出的地区、缩放和边界操作。通用流程默认 `20261225.pmtiles`，不自动追每日最新版。保留旧浙江 `20261109` 配方与累计账本。规划和直接制图都从地区表读取省名、预设地名和别名。未另指定 ID 时，浙江冻结框配 `--name 杭州`、`杭州市`、`Hangzhou`、`浙江全省` 等均得到 `zhejiang`。凡使用 `zhejiang` 身份，制作与验盘都必须按冻结摘要核对多边形。浙江同名异框标注为自定义矩形，使用 `custom-zhejiang-<12位摘要>`。直接冒用 `--id zhejiang` 的异框会被拒绝。浙江预设需另取 `config/maps/zhejiang-region.geojson`，不得用矩形代替。独立自举目录不附该多边形。其他地区按预设或明确的自定义框制作。

独立核验并另存 `region-map/region-manifest.json` 的 SHA-256。保留其指向的同批归档、边界和 POI。组装时 `resources/maps/manifest.json` 与 `build-records/map-receipt.json` 保存同一份地区清单收据，收据只核对同盘一致性。KeWeb 只索引程序内固定的坐标系提示，地区名、日期、警示和备注等可变文本不进入模型。私有制作日志留在盘外。缺索引、批次、摘要或范围不符时停止。

## 5. 用新空目录组装并验盘

```powershell
python -I -B scripts/ke_builder.py assemble --plan plan.json --pool pool --pool-index-sha256 <POOL_SHA256> --host-dir .ke --launcher-sha256 <LAUNCHER_SHA256> --map-dir region-map --map-sha256 <MAP_SHA256> --out release --verify --json
```

完整制盘在已审源码目录运行。将占位符替换为另外取得并核准的摘要。`package/` 必须含 `Start-KE.exe`、`guide.html`、资源首页、vendor 和地图 UI，以及经 `prepare-manuals.py` 核验的 `resources/manuals/` 目录、索引和九份机构原件。`--host-dir` 指工作根目录，按 `config/components.json` 准备 ke-web、kiwix、map-ui、ocr、glyphs 的文件和收据。盘根 `LICENSE` 和 `THIRD-PARTY.md` 必须与已审源码一致。解包全部运行库后，`runtime-version.json` 绑定 b13267 主归档、服务端和全部 DLL，CUDA 目录含同批 cudart。其他 EXE 原样保留在 `tools/<资产 ID>/`，不作为运行入口。缺少 CUDA 依赖不能认定宿主完整。

仅检查已有部分可另用下列命令。不要在原件、用户目录或已有盘上覆盖写入。

```powershell
python -I -B scripts/ke_builder.py assemble --plan plan.json --pool pool --pool-index-sha256 <POOL_SHA256> --out preview --allow-partial --verify --json
```

`direct_complete` 只汇报直取件。逐项看 `core_missing`、`host_missing`、`missing_assets`、`map_status` 和 `manual_or_range_pending`。预览可成功退出，`complete=false` 时不得称整版齐备。另核 `SHA256SUMS`、完整目录和 `release-manifest.json`。将本次验盘返回的 `release_manifest_sha256` 保存在盘外。独立复验时使用这份可信摘要，不能用待验盘自己重算的值代替。移交前仍需真实断网、硬件、缺片、低内存、只读和退出清理验收。`distribution_blocked` 保持有效。

```powershell
python -I -B scripts/ke_builder.py verify --release release --release-manifest-sha256 <RELEASE_MANIFEST_SHA256> --json
```

## 6. 生成独立 Agent 自举目录

```powershell
python -I -B scripts/ke_builder.py assemble-seed --out agent-seed --json
```

目录实际文件总长严格小于 1 MiB（1,048,576 B），含可独立再生成的 `find.html`、Tier-A 规则、检索脚本、`LICENSE`、`THIRD-PARTY.md`、`SHA256SUMS` 和 `seed-manifest.json`。另存两份表的摘要并核对目录。缺原件时只显示已审可用范围及缺口。不要把这个目录当作完整宿主或已制地图。

自举目录共 24 件，用 `THIRD-PARTY.md` 替换旧版的 `config/profiles.json`。按相对路径区分大小写排序，每行写小写 SHA-256、两个空格、正斜杠路径和 LF，再对整份 UTF-8 清单求 SHA-256。源码版下一行仅供盘外核对，导出时省略，以免摘要包含自身。

<!-- checkout-only:agent-digest --> 本次自举目录共 894,995 B，全部 24 件的清单 SHA-256 为 `c7a8074e211dc33cc81eb799b39d01ed66a86ddacc43f997b298ab9e9b6c18e2`。

另外两种交接物有独立上限。静态种子 `ke_seed.py` 的 ZIP 和展开总长均严格小于 350,000 B，一体化 Starter `ke_starter.py` 的 ZIP 须严格小于 995,000 B 才能通过发布回归，格式限制为严格小于 1,000,000 B。二者及 Fetch、Practice、Readings、Repair 均随附相同的 `LICENSE-MIT.txt`。静态模板有 14 处链接等十份 PDF 到位后才可读。
