# 把 KE 交给另一位使用者和他的 Agent

只带一个文件时，选 **KE-v0.3-agent.zip**。收件人可以直接读小册、记账、做纸笔练习。能联网时，按所选任务补原件，或列出制盘所需的模型与工具。这个包不到 1 MB，不依赖 Git、模型、账号或外部安装器。制盘仍需对应源码和构建环境。

## 收到 ZIP

1. 从可信来源另存整包的 SHA-256。在 Windows 用 `Get-FileHash -LiteralPath .\KE-v0.3-agent.zip -Algorithm SHA256` 比对，确认一致才解压到全新本地目录。
2. 双击解压后的 `index.html`。只有文本阅读器时打开 `pocket/core/KE.txt`。账本数据另存，保留原始空白表。
3. 有 Python 3.10 或以上版本时，在解压根目录运行 `python -I -B check.py`。持有独立的内层清单摘要时，加上 `--sha256` 和该摘要。这个值与整包摘要不同。检查只覆盖收到的目录，多一个文件、少一个文件、放入链接或内容变化都会失败。
4. 请 Agent 先读 `AGENTS.md` 和 `routes.json`。下面各条命令彼此独立，均不联网、不写入。选定后把相应子目录完整复制到另一处工作区，在那里按子目录说明取件或恢复。不要在交接目录做实验。

```powershell
python -I -B seed/ke_sow.py plan --cache work-seed
python -I -B readings/ke_readings.py plan
python -I -B practice/ke_practice.py plan
python -I -B take/ke_fetch.py plan --capacity 128 --omit-map-pages --wiki-mirror kiwix --json
python -I -B take/ke_map_text.py plan
python -I -B take/ke_fetch.py plan --capacity 32 --module ke-web ocr maps map-ui glyphs manuals --omit-map-pages --json
```

每条命令退出码应为 0。示例中的 128 GB 可以调整。32 GB 起有地图，64 GB 起支持替代百科镜像，其他组合按[下载说明](FETCH.md)选择。地图来源正文的联网步骤另需系统 curl。没有 Python 也能直接读 `take/plans.json`。原始网页已变化时，改按[正文锁定方案](PLAN.md)处理。

最后一条借用 32 GB 清单，只列[无模型阅读版](READER.md)所需六个模块的 52 件输入，含制作工具共 422,439,119 字节。这个选择在 `routes.json` 的 `reader` 项。另验地图正文，区域底图、工具准备和成品组装留给具备源码的制作端。只要网页、原文和纸笔练习时，选下表的 `seed` 更小。

## 只拿所需的部分

| 子目录 | 离线能做什么 | 可补的内容 |
|---|---|---|
| `pocket` | 读随身小册、登记和复算物资 | 无 |
| `practice` | 练习观察、交接与纸笔纠错 | [六份实践原文](PRACTICE.md)，34,663,897 字节 |
| `readings` | 选择题材并查来源和限制 | [纸盒、量杯和自行车图解](READINGS.md)，含公告共 6,947,850 字节 |
| `seed` | 列出静态版缺件和所需预算 | [十份原文](SEED.md)，37,903,022 字节，重建静态成品 ZIP 共 38,203,173 字节，展开后 38,199,135 字节（含离网电力与换算卡） |
| `take` | 查询六档容量及 128 GB 的其他组合 | [逐件清单](FETCH.md)，模型、运行器、百科等按需获取 |
| `repair` | 借可信分块清单查找缺块 | [从同版副本](BLOCKS.md)或[按锁定来源](RANGES.md)取回指定内容 |

各行有重合，不能直接相加。`seed` 的十件已包含 `practice` 的六件和 `take` 中的四件机构 PDF。示例 128 GB 方案的普通直取件合计 75,098,844,776 字节，地图正文、区域底图、组装和缓存另算。空间试算可双击 `capacity.html`。计划只有来源和预期摘要，须自行核对实际收到的字节。若另有[扫码小册](PAPER.md)，看 `paper.txt` 和 `ke_leaf.py`。

## 用源码制作

从可信的干净仓库根目录运行。无需网络、本地原件或已有 ZIP。第一次只在内存生成并报告预计摘要。第二次要求摘要一致，只往已有目录写入新文件。

```powershell
$plan = python -I -B scripts/ke_starter.py | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or !$plan.sha256) { throw '无法取得交接包摘要' }
$plan
if (!(Test-Path -LiteralPath .ke)) { New-Item -ItemType Directory .ke | Out-Null }
python -I -B scripts/ke_starter.py --out .ke/KE-v0.3-agent.zip --expect-sha256 $plan.sha256
if ($LASTEXITCODE -ne 0) { throw '生成交接包失败' }
Get-FileHash -LiteralPath .ke\KE-v0.3-agent.zip -Algorithm SHA256
```

只取已锁定的六组文件、容量页、纸面还原工具和导航。每组保留原始清单，可单独复验。外层使用固定元数据和无压缩 ZIP，避免压缩库差异影响交接。文件均为公开输入的描述、脚本或自有阅读材料，不含既有下载、程序二进制文件或个人使用记录。`starter/` 仅有导航模板，请在生成的包里打开首页。

## 本版记录

- 整包 994,359 字节，解压后 88 项、983,357 字节。根表 87 行，不含自身。距 1,000,000 B 上限还余 5,641 B，距 995,000 B 回归上限还余 641 B（达到上限即不通过）。
- 六种含 Python 的交付包均附完整的 `LICENSE-MIT.txt`。Starter 根目录及可单独复制的 `take/`、`seed/`、`practice/`、`readings/` 和 `repair/` 各有一份，与相应独立包逐字节一致。每份 1,491 字节，SHA-256 为 `b87eb149349738efb3350ec8c846e0c85eadf7d2bc86c0c30744fcbe6d98ed2f`。复制子目录时请保留许可文件和该目录的校验表。
- 整包 SHA-256 为 `7ba0afe57d6d4f820af0bb27da4efdeebbe49ba3f75794d8e58f79a7d482e31f`。
- 根目录 `SHA256SUMS` 的 SHA-256 为 `23c9c628204d103057033b623fdcf474519721e27326356fe2353b76f30cf63c`。

静态种子 `ke_seed.py` 的 ZIP 和全部成员展开后的字节合计都须严格小于 350,000 B，Starter `ke_starter.py` 的 ZIP 严格小于 1,000,000 B，Agent 自举目录 `assemble-seed` 的实际文件总长严格小于 1 MiB（1,048,576 B）。

种子模板和 Starter 的 `seed/template/` 各有 14 处预期延后补齐的 PDF 链接。检索页和手册目录各引用四份 CDC 原件，实践页引用六份 PDF，共十个目标。只有重建并核验静态成品后才能打开这些原文。

`pocket/core/KE.txt` 保留扫码恢复器 `ke_leaf.py` 锁定的历史 v0.2 字节。该标记只指纸本兼容文本，交接包、网页和制作入口均以 v0.3 标识。

- Windows 含中文、空格的空目录实测。六组文件与分别制作的独立包逐件相同。六条只读命令与六档默认计划均可运行，退出后目录复检通过。另有 `python -B tests/test_ke_starter.py` 覆盖坏摘要、额外文件和缺件等情况。

本版为个人候选，状态为 `distribution_blocked`。收到相同字节不代表上游仍可用。批量转交第三方原件、程序或完整制盘成果前，仍需确认用途、许可和验收结果。
