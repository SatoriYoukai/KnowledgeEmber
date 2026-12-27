# 把 10 份公开原文还原为同一份 KE 静态阅读包

接收者只需一个可信的种子 ZIP、**从包外独立取得的种子 SHA-256** 和 Python 3.10 以上版本。无需 Git、KE 源码、仓库权限或第三方 Python 包。只有 `fetch` 需要网络。已有校验通过的十件输入时，全程可离线。

本版只重建 `KE-v0.3-static-direct.zip`。其中有 22 项模板（含随身小册、本土应急电话与单位换算卡、离网电力与冷存手册、电力续航计算器及分级检索页）和 10 件 PDF，支持本地阅读、检索、小册、离网电力估算、练习与空白台账。没有印刷附件、模型、地图包、百科或可执行程序。状态为 `distribution_blocked`。公开地址和字节验证均不能替代内容审核或分发授权。

## 接收者与 Agent 的操作步骤

### 先核对种子，再运行脚本

在自己可写的全新工作目录放入种子 ZIP。以下 PowerShell 示例均在这个目录运行。请先核对来源。**不要使用静态成品的摘要校验种子。** 没有独立可信的种子摘要时，不要解压或运行。

```powershell
$seed = '.\KE-v0.3-static-seed.zip'
$trusted = Read-Host '输入从可信渠道另存的种子 ZIP SHA-256'
if ($trusted -notmatch '^[0-9a-fA-F]{64}$' -or (Get-FileHash -LiteralPath $seed -Algorithm SHA256).Hash -ine $trusted) {
    throw '种子核验未通过'
}
if (Test-Path -LiteralPath .\seed) { throw '请使用全新的 seed 目录' }
python -I -B -m zipfile -e $seed seed
if ($LASTEXITCODE -ne 0) { throw '解压失败，请保留原件' }
```

先读 `seed/AGENTS.md`。导出时，脚本从 `ke_sow.py` 的 `TARGET_SIZE` 和 `TARGET_SHA` 生成这份说明中的成品规格，并校验整份说明的摘要。在 **seed 的上一级目录** 继续。不要把缓存、输出或私人资料放进解压目录。密钥、账号、个人笔记和填过的台账都不需要提供。

### 读取计划，按预算取件

```powershell
python -I -B seed/ke_sow.py plan --cache assets
if ($LASTEXITCODE -ne 0) { throw '计划读取失败' }
```

所有命令成功时向标准输出写入 JSON。先检查退出码，再解析结果。`downloads` 列出每件来源、预期长度、SHA-256、缓存名及 ZIP 内目标。`plan` 只读检查已有文件。空缓存时 `remaining_bytes` 为 **37,903,022**。四份手册 PDF 合计 3,239,125 字节，六份练习参考 PDF 合计 34,663,897 字节。缓存、成品及解压后的内容分别占空间。在同一盘保留三者时请准备超过 115 MB 可用空间，另计文件系统开销。

获取联网及流量授权后才可执行下条命令。已有完整缓存可以直接跳到复验。

```powershell
python -I -B seed/ke_sow.py fetch --cache assets --budget-bytes 37903022
if ($LASTEXITCODE -ne 0) { throw '取件未完成，保留缓存并检查错误' }
```

- 每次 `fetch` 必须显式指定本次文件载荷的字节预算。预算不足时不发请求。协议、代理和重试开销另计。不要并行写同一缓存。程序只接受已锁定的 HTTPS 输入及同主机 HTTPS 重定向。
- 遇到中断，先重新 `plan`，在剩余授权预算内续传。断点要求服务器返回正确的范围和长度。已有完整 `.part` 文件也须用 `fetch` 校验并转为最终缓存名，此时可按剩余量指定 0 字节。
- 如有其他已知来源的同版原件，可在新缓存中按 `downloads[].cache` 指定的名字保存，每项为 `<sha256>.asset`。仅文件名相同不能证明内容一致。缓存仅允许这十个目标及其对应断点，勿混入其他文件。不传 `--cache` 时会使用解压目录同级的 `seed-assets`。
- 网络不可达、上游换版、缓存损坏或目录内有未知文件时，保留现场，另建新目录核实。不能改 URL、放宽摘要、忽略 TLS 或执行下载件。不要在多人同时编辑的目录中操作。

### 离线复验和组装

```powershell
python -I -B seed/ke_sow.py verify --cache assets
if ($LASTEXITCODE -ne 0) { throw '缺件或校验不符' }
python -I -B seed/ke_sow.py build --cache assets --out KE-v0.3-static-direct.zip
if ($LASTEXITCODE -ne 0) { throw '静态包组装失败' }
Get-FileHash -LiteralPath .\KE-v0.3-static-direct.zip -Algorithm SHA256
```

`verify` 应返回 `verified_count = 10`。`build` 只创建位于种子和缓存之外的新 ZIP，不覆盖已有文件。它再次校验输入，逐件写进临时文件，核对完整 ZIP 指纹后才发布并复读。预期成品为 **32 项、38,203,173 字节**，SHA-256 为 `03aeeb5b8a0e5ae3a17ab921b4a09f7485685050a1ffd44a845a5485431eda35`。复核通过后再解压到空目录，从 `index.html` 或 `KE.txt` 开始。

## 制作端

在可信源码仓库根目录从以下两种做法中选一种。省略 `--out` 时只打印计划。可以用绝对路径，请勿使用 `..`、链接或共享目录。

### 只有源码

用现有小册、索引生成器、实践册和公开输入清单重做模板。无需联网、缓存和已有成品。

```powershell
python -I -B scripts/ke_seed.py --from-source --out .ke/KE-v0.3-static-seed.zip
if ($LASTEXITCODE -ne 0) { throw '从源码生成种子失败' }
Get-FileHash -LiteralPath .ke\KE-v0.3-static-seed.zip -Algorithm SHA256
```

这条路径核对 22 项模板，十件 PDF 只登记预定的来源、长度和摘要。报告中的 `verified_pdfs` 和 `downloaded_bytes` 都应为零，`target_verified` 应为假。模板目录缺原文，不能作为阅读成品。接收者仍需按上文取件和组装。

### 已有静态直取版

若希望同时核对手头的静态成品，使用 `--direct` 指定上文的完整 ZIP。`incoming` 为自备目录。

```powershell
$direct = (Resolve-Path -LiteralPath .\incoming\KE-v0.3-static-direct.zip).Path
python -B scripts/ke_seed.py --direct $direct --out .ke/KE-v0.3-static-seed.zip
if ($LASTEXITCODE -ne 0) { throw '种子导出失败' }
Get-FileHash -LiteralPath .ke\KE-v0.3-static-seed.zip -Algorithm SHA256
```

种子共 28 个成员。`template/` 内有 22 项，根目录另有 `AGENTS.md`、`seed.json`、`ke_sow.py`、`ke_catalog.py`、`LICENSE-MIT.txt` 和 `SHA256SUMS`。根表登记前 27 项，不含自身。许可文件保留代码的完整 MIT 版权及许可声明。十份 PDF 只保留公开取件信息和目标映射。

从源码或成品导出时，`ke_seed.py` 分别检查种子 ZIP 和全部成员展开后的字节合计。两项都必须严格小于 350,000 B，等于上限也会拒绝。Starter `ke_starter.py` 的 ZIP 须严格小于 995,000 B 才能通过发布回归，构建器的格式上限为 1,000,000 B（不含），Agent 自举目录 `assemble-seed` 的实际文件总长严格小于 1 MiB（1,048,576 B）。

种子模板和 Starter 的 `seed/template/` 各有 14 处预期延后补齐的 PDF 链接。检索页和手册目录各引用四份 CDC 原件，实践页引用六份 PDF，共十个目标。只有重建并核验静态成品后才能打开这些原文。

种子 ZIP 采用 DEFLATE 压缩。脚本版本或压缩库变化可能改变种子摘要，每次交付都要按新实物另存并核对。成品 ZIP 使用固定排序、元数据和无压缩写法，最终摘要必须完全一致。接收端会校验种子目录完整性、模板校验表、下载器及十件映射。包内摘要不能证明发布者身份，必须先核对整包。

## 与 Agent 自举目录的区别

本轮 `assemble-seed` 实测 24 个文件，共 894,995 B。`SHA256SUMS` 登记 22 个文件，不含自身及 `seed-manifest.json`。目录含 `THIRD-PARTY.md`，不再携带旧版 `config/profiles.json`。为避免自引用，包内 `AGENT-START.md` 省略源码版标记为 `checkout-only:agent-digest` 的指纹行。独立目录再次生成的全部字节相同。`find.html` 为 34,948 B，已核对脚本 CSP 和 Tier-A 检索。浙江真实边界未随附，须按 `seed-manifest.json` 记录的冻结摘要另取，不能用矩形替代。

| 对象 | SHA-256 |
|---|---|
| 自举目录的 `SHA256SUMS` | `202995f45c5d2a42bce68979bae999628d6a4623bd0e469b4131a5fad7cdd31b` |
| `seed-manifest.json` | `e07a159a4f15d89400604279ff74793614a7f5c6ff972764064bd1f221715ce5` |
| 全部 24 个文件的清单 | `c7a8074e211dc33cc81eb799b39d01ed66a86ddacc43f997b298ab9e9b6c18e2` |

全目录摘要按区分大小写的相对路径升序计算，每行是小写 SHA-256、两个空格、用斜杠分隔的相对路径和 LF。对整张 UTF-8 表求 SHA-256，不在目录内增写文件。

## 复验范围

```powershell
python -B tests/test_ke_seed.py -v
python -B tests/test_seed_from_source.py -v
```

合成测试禁止网络访问，覆盖预算、断点、错误响应、恶意成员、改写清单、链接、已有目标与重建一致性。下列重封使用 Windows Python 3.12.5 和十份本地验真的 PDF。

### 现行 v0.3 实测指纹（32 项，含离网电力手册、计算器与本土换算卡）

- 源码路线与已验成品路线生成的静态种子逐字节相同。压缩后 140,395 B，展开 333,999 B。ZIP SHA-256 为 `53e75163869f230a44a0a842687776bc249ebb4d5eed6884f143d05e28ee83a8`。根表 27 行，SHA-256 为 `d3d5f0f7b48965be2c7f32b8627738e990c74ff5f7050b625cc199cdeaa3ffcf`。
- `ke_seed.py --from-source` 与 `ke_seed.py --direct` 的 `template/SHA256SUMS`，和 `ke_static.py build` 与 `ke_sow.py build` 的根 `SHA256SUMS` 四路逐字节相同。该表 31 行，SHA-256 为 `d53f2aa8e5f69f3ca9af73c0115cf23031d2bb6826f34aaeefcc3f3c181132e6`。两条成品路线的 ZIP 也逐字节相同，展开 38,199,135 B，实查本地缺链 0。
- 修改教学参考条目后重建会失败，缺原文的模板也过不了实物复验。

### 历史 v0.2 实测档案（2026-12-15，28 项 / 38,069,767 字节，仅作历史对照）

> **注意**：以下为 v0.2 旧版（未纳入离网电力手册、电力计算器与本土应急换算卡前）的实测档案，**不是现行 v0.3 的校验值**，切勿拿旧摘要校验现行 v0.3 种子或成品。

2026 年 12 月 15 日曾对 v0.2 旧版做过一次端到端真实取件：从单独解压的 82,682 字节旧版种子 ZIP（SHA-256 为 `a1e01324449476f811c71a2188f9ac23f585c3c9479b4fffb4a692da54c910b3`）开始，空缓存下载并核验 10 件 PDF（37,903,022 字节），离线组包得到旧版 **28 项、38,069,767 字节** 成品，再次零预算复验新增载荷为零。这些结果仅对应 2026-12-15 锁定的 v0.2 旧版，不能保证上游持续可用，对外分发审核仍未放行。
