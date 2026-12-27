# 智识火种 · Knowledge Ember (KE v0.3)

**让普通人在断网、停电后，仍能用手边的设备查阅、理解、传授知识，并继续解决现实问题。** KE 将可直接阅读的离线小册、离网电力工具、权威机构原文、地区离线地图、带图百科、离线检索问答与本地小模型分层保存——每一层都能脱离其余层独立发挥作用。

> 制盘请先读 [Agent 操作说明](AGENT-START.md)。Python 3.10+ 标准库支持规划、取件与校验。区域提取另需外部 `pmtiles`，完整组装还需已验的 UI、九份机构原件和宿主组件。

v0.3 离线工程版 · 主目标为 Windows x64（兼顾手机局域网只读扫码） · Layer 0 公开开源底座（`open_redistributable`） · Layer 1 第三方载荷按许可分轨自取

---

## v0.3 核心升级一览

1. **分开交付自有底座与第三方载荷**
   - **Layer 0** 含 MIT 代码、CC0 自有小册、离网电力手册、计算器、换算卡、[共享规则](config/tier-a-rules.json)、[资产清单](config/v03-manifest.json)与制作脚本，不含第三方权重或 ZIM。适用范围见 [LICENSE](LICENSE)。
   - **Layer 1** 共 84 项。33 项 Tier A 中 31 项锁定 SHA-256，另两项分别为 Protomaps 区域提取和 Geofabrik 每日快照。再分发前仍须逐件核对许可、署名、通知、相同方式共享及数据库相关义务。51 项 Tier B 仅供个人按清单自取，需显式选择 `--tier include_tier_b`，禁止二次分发。
   - 84 项中有 **76 项可自动直取、7 项仅列人工入口、1 项需区域提取**。四份美军 PDF 仅登记历史 SHA-1、MD5 和字节长度，未锁定 SHA-256 或 SHA-512。它们只列人工入口，在锁定独立强摘要前，取件器不会下载它们。直取与区域提取的预算分别核准。
2. **128 GB 默认盘在 A+B 轨给知识与地图预留的载荷占比约 83%（实测 82.95%）**
   - `v03-community` 统一采用 `llama.cpp b13267`。Qwen4-35B-A3B 改为独立选装，须容量至少 128 GB 且显式传入 `--include-addon-35b`。与旧社区盘相比，默认方案的模型及运行器合计减少约 31.4–32.0 GB。
   - 规划器按硬件和容量选择 1.7B、4B、9B 等候选模型。32 GB 及以上未选装 35B 时，模型和运行器占可用空间、计划载荷及直取展开量的比例均不超过 25%。下表两种 128 GB 默认方案为知识与地图预留 **76.29–76.68 GiB**，占载荷的比例按一位小数显示，A 轨为 **83.4%**，A+B 轨为 **83.0%**。性能需在目标机实测。详见[容量取舍](docs/CAPACITY.md)。
3. **离网电力韧性与 Tier A 生命安全分级（零自编医疗 + 共享规则硬阻断）**
   - 新增 [离网电力与冷存韧性手册](offgrid-power/index.html)（纯文本版 [`OFFGRID-POWER.txt`](offgrid-power/OFFGRID-POWER.txt)）：直流直驱、光伏×磷酸铁锂两档配比、锂电芯本体温度 `< 0°C` 严禁充电、`0°C ≤ T < 5°C` 提示低温临界限流或预热（计算器两档均按 0 Wh 可用充电缓冲处理）、75°C 热态纯铜线径/NEC 60°C 载流/保险丝规格与 SSD（JESD218B.01）/HDD/M-DISC 竖直冷存维护。
   - [离网电力与续航计算器](examples/powercalc/index.html)可离线运行 6 组基准自检，估算容量、温度影响、直流与逆变损耗、线径及保险丝。光伏理论潜力单列，启动电压不足、超出工作窗或控制器规格未核定时不计入可用充电量。计算器不控制硬件。
   - 按[内容安全分级规则](docs/CONTENT-TIERS.md)和[共享规则](config/tier-a-rules.json)，Tier A 医疗急救、毒理中毒、应急净水与用药剂量**严禁自编处置步骤**，仅索引经校验的权威机构原件（WikiMed 明确标为“医学百科背景阅读”，Borden / Hesperian 归入 Tier B 独立核查），配套零临床判断的 [中国本土应急电话与单位换算伴随卡](core/locale-cn-card.html)（120/119/110/122/12395 及 °F↔°C、美制加仑↔升、英尺↔米精确/近似换算），在 `ke-web.exe /ask/` 中命中 Tier-A 规则时只返回核准原文或缺件提示。规则覆盖范围须单独验收。
4. **通用 9 省市 + 自定义 BBox 离线地图（WGS-84）与参考地标索引**
   - 新增 `scripts/prepare-region-map.py` 与 [`config/maps/regions.json`](config/maps/regions.json)，内置 **9 个省市预设**（`zhejiang` 浙江、`beijing` 北京、`shanghai` 上海、`guangdong` 广东、`sichuan` 四川、`jiangsu` 江苏、`hubei` 湖北、`shaanxi` 陕西、`chongqing` 重庆），未内置地区须显式传 `--bbox` 与 `--name`（预设和自定框均默认排除全国 OSM，另选时须在规划与取件两步都加 `--include-national-osm`），内置 **1 GiB HTTP Range 硬护栏**、少量公开参考地标索引（`poi-index.json`，`coord_precision=landmark_reference`，含城市、少量代表性三甲医院/交通枢纽/开阔地标，**非精确出入口亦非全区应急避难场所或医疗设施全集**），并在界面明确标注 **WGS-84 与高德/腾讯 GCJ-02 存在 300–500 米偏差**。
5. **手机只读局域网扫码共享（`/lan/`）、离线盘内检索（`/ask/`）与懒启动百科**
   - `ke-web.exe --root <DIR> --lan-readonly`（亦可在 `Start-KE.exe` 一键开启；Windows 可执行程序需经仓库 `.NET 10` / `.NET Framework 4` 脚本构建或从发行产物获取）生成**纯离线本地 SVG 二维码（`/lan/`）**，供停电时低功耗手机扫码只读查阅小册、离网电力、计算器、地图与原文，硬阻断 `/coding/`、`/api/coding/*` 与全部写入请求，且在未显式配置 `--llama-url` 时对 `/api/ask` 零回环端口探测。
   - `/api/search` 和 `/api/ask` 共用同一检索与分级入口。Python、静态页和本机服务都先检查紧急信号，再按已核验原件判断一般保护。两级保护都只提供原件、伴随卡与缺口提示。普通检索采用离线 BM25。只有整句通过闭世界技术词表，且五份已审非机构技术正文中有匹配片段，才可在启用并绑定本机模型时进入 `rag_llm`。在 `/api/ask` 中，开关模型共用同一范围检查。域外问题返回 `out_of_scope` 和空证据，提示求助或重新提问。已识别主题缺少正文依据时返回 `no_evidence`，仅命中伴随卡时只能查阅卡片。详见[准入条件](docs/CONTENT-TIERS.md)。
   - 中文维基 Kiwix 服务默认按需**懒启动**，未打开百科前零后台内存与电量占用。

---

## 立即打开（零安装、零联网）

下载源码或打开成品盘后，先用不依赖模型的纯静态入口：

- [随身小册（网页版）](core/index.html) / [随身小册（纯文本）](core/KE.txt) — 家庭联络、物资台账、余量计算、消息核对与停电纸笔课，支持打印五张 A4。
- [离网电力与冷存手册（网页版）](offgrid-power/index.html) / [纯文本版](offgrid-power/OFFGRID-POWER.txt) — 停电后如何给手机/电脑直流供电与维护冷存介质。
- [离网电力与续航计算器](examples/powercalc/index.html) — 离线估算可用电量、光伏产出与纯铜线径/保险丝。锂电芯低于 0°C 禁充，0°C 至不足 5°C 提示限流或预热，两档计入 0 Wh。
- [中国本土应急电话与单位换算卡](core/locale-cn-card.html) — 120/119/110/122/12395 与 °F/加仑/英尺换算（不含医疗剂量）。
- [物资流水账](examples/stockbook/index.html)（[两人交接练习](examples/stockbook/README.md)）与 [容量试算页](examples/capacity/index.html)。
- 只有完成宿主和原件组装的盘才提供整套 `guide.html`、`find.html` 和 `Start-KE.exe` 入口。`complete` 说明制盘文件状态，实机断网推理与分发另验。

---

## 六步自助制盘（面向 AI Agent 与人类制作者）

以下示例按 128 GB、16 GB RAM、8 GB VRAM、浙江和 Tier A 规划。共选入 24 项，其中直取 23 项，资产池预计 96,584,392,907 B。计划生成的 `--max-bytes` 含元数据余量，示例为 96,615,850,202 B。实际执行前请替换占位值，单独核准取件与地图预算。缺少正整数预算时取件器拒绝执行。Tier A 不含专有 cudart，此例选入了 CUDA 运行器，只能按 `complete=false` 检查部分副本。

```powershell
# 1. 离线审计 Layer 0、84 项许可证据和禁源策略（零联网、零写入）
python -I -B scripts/ke_builder.py audit-license --json

# 2. 按目标 U 盘与目标主机硬件动态规划（支持 4/32/64/128/256/512 GB 任意正整数容量）
python -I -B scripts/ke_builder.py plan `
  --disk-gb 128 --ram-gb 16 --vram-gb 8 --region 浙江 `
  --mirror-preset cn --tier tier_a_only --json --out ke-plan-128gb.json

# 3. 核准预算后取件，独立保存 pool_index_sha256
python -I -B scripts/ke_builder.py fetch `
  --plan ke-plan-128gb.json --pool pool --mirror-preset cn --max-bytes <APPROVED_BYTE_BUDGET> --json

# 4. 生成指定省/区 WGS-84 离线地图预算（内置 9 省市或传 --bbox ... --name ...，先 --dry-run 核对 <=1 GiB）
python -I -B scripts/prepare-region-map.py --region zhejiang --maxzoom 14 --output-dir region-map --dry-run
# 另获授权并准备好 pmtiles 后执行正式提取
python -I -B scripts/prepare-region-map.py --region zhejiang --maxzoom 14 --output-dir region-map

# 5. 从已审源码、宿主工作目录、资产池和正式地图组装到新目录
python -I -B scripts/ke_builder.py assemble `
  --plan ke-plan-128gb.json --pool pool --pool-index-sha256 <POOL_SHA256> `
  --host-dir .ke --launcher-sha256 <LAUNCHER_SHA256> `
  --map-dir region-map --map-sha256 <MAP_SHA256> --out release --allow-partial --verify --json

# 6. 生成小于 1 MiB 的独立 Agent 自举目录
python -I -B scripts/ke_builder.py assemble-seed --out .ke/ke-v03-seed --json
```

### 典型容量方案

按浙江预设运行 `ke_builder.py plan`。预计可用空间取标称字节的 96.5%。先扣恢复空间，以及五类固定宿主 576,812,123 B 和随盘文件、启动器、生成件的 81 MiB 预留，再选择模型与知识资产。**计划成品**含上述宿主和随盘成本，恢复空间另留。载荷只含模型、运行器、知识与地图。选入项数含手工和区域提取项。4 GB 档不要求区域地图，入口会说明未安装。请用本机服务打开首页，只有核验地区清单与文件后才启用地图链接。

[默认容量网格](tests/check_v03_grid.py)按浙江预设、两种许可轨和六种内存组合验收。32–256 GB 标准盘共 2,700 组，模型与运行器合计占可用空间、计划载荷和直取展开量均须 ≤25%，当前最高分别为 22.48%、24.49%、24.94%。4 GB 应急盘 12 组保留五类宿主（约 576.8 MB）与 1.7B 模型，仅限制模型与运行器占可用空间 ≤50%，含恢复预留须装入单盘。1 GB 纯种子档 12 组模型占比 0%，直取载荷为零。显式选装 35B 另按可用空间的 45% 核算。

| 标称介质 | 预计可用 | 档位 | RAM / VRAM | 许可轨 | 模型和运行器 | 模型占可用 / 占载荷 | 知识和地图 | 知识占载荷 | 计划成品 | 选入 / 直取 |
|---:|---:|---|---:|---|---:|---:|---:|---:|---:|---:|
| 4 GB | 3.59 GiB | `v03-pocket` | 4 / 0 GB | Tier A | 1.71 GiB | 47.7% / 76.8% | 0.52 GiB | 23.2% | 2.85 GiB | 7 / 7 |
| 32 GB | 28.76 GiB | `v03-field` | 8 / 4 GB | Tier A | 2.60 GiB | 9.0% / 14.2% | 15.69 GiB | 85.8% | 18.91 GiB | 13 / 12 |
| 32 GB | 28.76 GiB | `v03-field` | 8 / 4 GB | Tier A+B | 3.13 GiB | 10.9% / 12.6% | 21.66 GiB | 87.4% | 25.41 GiB | 49 / 41 |
| 64 GB | 57.52 GiB | `v03-balanced` | 16 / 8 GB | Tier A | 2.60 GiB | 4.5% / 8.7% | 27.22 GiB | 91.3% | 30.43 GiB | 18 / 17 |
| 64 GB | 57.52 GiB | `v03-balanced` | 16 / 8 GB | Tier A+B | 12.46 GiB | 21.7% / 23.6% | 40.39 GiB | 76.4% | 53.47 GiB | 53 / 45 |
| 128 GB | 115.04 GiB | `v03-community` | 16 / 8 GB | Tier A | 15.22 GiB | 13.2% / 16.6% | 76.29 GiB | 83.4% | 92.13 GiB | 24 / 23 |
| 128 GB | 115.04 GiB | `v03-community` | 16 / 8 GB | Tier A+B | 15.76 GiB | 13.7% / 17.0% | 76.68 GiB | 83.0% | 93.06 GiB | 72 / 64 |
| 256 GB | 230.07 GiB | `v03-archive` | 32 / 16 GB | Tier A+B | 20.39 GiB | 8.9% / 12.6% | 141.15 GiB | 87.4% | 162.16 GiB | 74 / 66 |
| 256 GB | 230.07 GiB | `v03-archive+addon-35b` | 48 / 16 GB | Tier A+B | 54.00 GiB | 23.5% / 27.7% | 141.15 GiB | 72.3% | 195.77 GiB | 77 / 69 |

> 完整 10 档（含 `128 GB + addon-35b` 及同卷硬链接/跨卷复制峰值对照）见 [容量取舍](docs/CAPACITY.md)。

---

## 独立小包、静态资料夹与离线修复工具

静态种子的 ZIP 与展开成员总和均须小于 **350,000 B**，Starter ZIP 须通过 **< 995,000 B** 的发布回归测试，构建器在 **1,000,000 B** 起拒绝生成。Agent 自举目录须小于 **1,048,576 B**。Fetch（take）、静态种子、Starter、Practice、Readings、Repair 六包均随附完整的 `LICENSE-MIT.txt`，各子包可独立复制。静态种子与 Starter 中的模板各有 14 处 PDF 引用，补齐十件原件后复验成品。

- **随身小包（纯小册 + 空白台账）**：`python -B scripts/ke_pack.py --pocket --out .ke/KE-Pocket.zip`
- **统一离线交接包（`< 1 MB`）**：[统一交接包说明](docs/STARTER.md)（`python -I -B scripts/ke_starter.py`，含更新后的小册、离网电力与换算卡模板清单及六条只读计划）
- **静态阅读包与重建种子**：[口袋资料夹](docs/STATIC.md) · [静态版重建包](docs/SEED.md) · [一张 A4 扫码保存小册](docs/PAPER.md) · [三项补充阅读](docs/READINGS.md) · [实践册](docs/PRACTICE.md)
- **无模型阅读版（≤ 500 MB）**：[阅读版说明](docs/READER.md)（含小册、离网电力、计算器、换算卡、机构原文、离线地图与 OCR）
- **验盘、纠错与异地补块**：`.\scripts\build-ke-verify.ps1 -Test`（[只读验盘](docs/INTEGRITY.md)）、`.\scripts\build-ke-recover.ps1 -Test`（[双副本恢复](docs/RECOVER.md)）、[XOR 校验](docs/PARITY.md)、[单件救援](docs/SALVAGE.md) / [XOR 单件救援](docs/SALVAGE-XOR.md)、[离线补块](docs/BLOCKS.md) / [范围补块](docs/RANGES.md)、[原版保留包](docs/KEEP.md)、[散件核对](docs/PINS.md)

---

## 文档索引

- **核心架构与治理**：[AI Agent 入口](AGENT-START.md) · [项目架构与验收边界](docs/ARCHITECTURE.md) · [内容安全分级](docs/CONTENT-TIERS.md) · [原文筛选与隔离](docs/CONTENT.md) · [容量与取舍](docs/CAPACITY.md)
- **下载、镜像与构建**：[多镜像取件与断点续传](docs/FETCH.md) · [下载与制盘计划](docs/PLAN.md) · [按模块下载](docs/MODULES.md) · [Windows 构建与组装](docs/BUILD.md) · [许可与来源总览](docs/NOTICES.md) · [第三方组件](THIRD-PARTY.md)
- **使用与评测**：[免启动检索](docs/SEARCH.md) · [第一次交接演练](docs/HANDOFF.md) · [模型来源与限制](docs/MODELS.md) · [实测记录](docs/VALIDATION.md) · [20 道中文评测任务](evaluation/README.md)

---

## 当前边界与安全提醒

- **Tier A 生命安全红线**：旧版六章自编手册已永久退出；盘内与检索器均禁止自编医疗急救、毒理、净水配比或用药剂量，务必核对权威机构原文与本土单位换算。
- **网络与写入隔离**：本地编程工作台（`/coding/`）与终端 CLI 仅限本机可信工作区使用；开启 `--lan-readonly` 面向手机共享时，所有编程与写入接口均被服务端硬阻断。
- 组装目录根部的 [LICENSE](LICENSE) 和 [THIRD-PARTY.md](THIRD-PARTY.md) 随盘校验。第三方模型、百科、地图、宿主和机构原件的**下载可行性与再分发授权须分开判断**。Tier A 须满足各上游许可，Tier B 仅供个人按清单自取，禁止二次分发。
