# 把 10 份公开原文还原为同一份 KE 静态阅读包

接收者只需一个可信的种子 ZIP、**从包外独立取得的种子 SHA-256** 和 Python 3.10 以上版本。无需 Git、KE 源码、仓库权限或第三方 Python 包。只有 `fetch` 需要网络。已有校验通过的十件输入时，全程可离线。

本版只重建 `KE-v0.2-static-direct.zip`。其中有 18 项模板和 10 件 PDF，支持本地阅读、检索、小册、练习与空白台账。没有印刷附件、模型、地图包、百科或可执行程序。状态为 `distribution_blocked`。公开地址和字节验证均不能替代内容审核或分发授权。

## 接收者与 Agent 的操作步骤

### 先核对种子，再运行脚本

在自己可写的全新工作目录放入种子 ZIP。以下 PowerShell 示例均在这个目录运行。请先核对来源。**不要使用静态成品的摘要校验种子。** 没有独立可信的种子摘要时，不要解压或运行。

```powershell
$seed = '.\KE-v0.2-static-seed.zip'
$trusted = Read-Host '输入从可信渠道另存的种子 ZIP SHA-256'
if ($trusted -notmatch '^[0-9a-fA-F]{64}$' -or (Get-FileHash -LiteralPath $seed -Algorithm SHA256).Hash -ine $trusted) {
    throw '种子核验未通过'
}
if (Test-Path -LiteralPath .\seed) { throw '请使用全新的 seed 目录' }
python -I -B -m zipfile -e $seed seed
if ($LASTEXITCODE -ne 0) { throw '解压失败，请保留原件' }
```

先读 `seed/AGENTS.md`。在 **seed 的上一级目录** 继续。不要把缓存、输出或私人资料放进解压目录。密钥、账号、个人笔记和填过的台账都不需要提供。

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
python -I -B seed/ke_sow.py build --cache assets --out KE-v0.2-static-direct.zip
if ($LASTEXITCODE -ne 0) { throw '静态包组装失败' }
Get-FileHash -LiteralPath .\KE-v0.2-static-direct.zip -Algorithm SHA256
```

`verify` 应返回 `verified_count = 10`。`build` 只创建位于种子和缓存之外的新 ZIP，不覆盖已有文件。它再次校验输入，逐件写进临时文件，核对完整 ZIP 指纹后才发布并复读。预期成品为 **28 项、38,069,767 字节**，SHA-256 为 `1066b6f4b247c424e2ceb0d8c448c99d075f171805e44f619aa18393d24cbb1f`。复核通过后再解压到空目录，从 `index.html` 或 `KE.txt` 开始。

## 制作端

在可信源码仓库根目录从以下两种做法中选一种。省略 `--out` 时只打印计划。可以用绝对路径，请勿使用 `..`、链接或共享目录。

### 只有源码

用现有小册、索引生成器、实践册和公开输入清单重做模板。无需联网、缓存和已有成品。

```powershell
python -I -B scripts/ke_seed.py --from-source --out .ke/KE-v0.2-static-seed.zip
if ($LASTEXITCODE -ne 0) { throw '从源码生成种子失败' }
Get-FileHash -LiteralPath .ke\KE-v0.2-static-seed.zip -Algorithm SHA256
```

这条路径核对 18 项模板，十件 PDF 只登记预定的来源、长度和摘要。报告中的 `verified_pdfs` 和 `downloaded_bytes` 都应为零，`target_verified` 应为假。模板目录缺原文，不能作为阅读成品。接收者仍需按上文取件和组装。

### 已有静态直取版

若希望同时核对手头的静态成品，使用 `--direct` 指定上文的完整 ZIP。`incoming` 为自备目录。

```powershell
$direct = (Resolve-Path -LiteralPath .\incoming\KE-v0.2-static-direct.zip).Path
python -B scripts/ke_seed.py --direct $direct --out .ke/KE-v0.2-static-seed.zip
if ($LASTEXITCODE -ne 0) { throw '种子导出失败' }
Get-FileHash -LiteralPath .ke\KE-v0.2-static-seed.zip -Algorithm SHA256
```

制作脚本先核对输入整包大小和固定摘要，再校验 ZIP 成员、顺序、权限、格式与各文件哈希。白名单外的条目、重复路径和链接均被拒绝。种子只写 23 项，包含 `template/` 下原样保留的 18 个小文件、`AGENTS.md`、`seed.json`、`ke_sow.py`、`ke_catalog.py` 和自身的 `SHA256SUMS`。十份 PDF 只保留公开取件信息和目标映射。种子不打包原文、实际缓存或制作机目录。

种子 ZIP 采用 DEFLATE 压缩。脚本版本或压缩库变化可能改变种子摘要，每次交付都要按新实物另存并核对。成品 ZIP 使用固定排序、元数据和无压缩写法，最终摘要必须完全一致。接收端会校验种子目录完整性、模板校验表、下载器及十件映射。包内摘要不能证明发布者身份，必须先核对整包。

## 复验范围

```powershell
python -B tests/test_ke_seed.py -v
python -B tests/test_seed_from_source.py -v
```

合成测试阻止实际网络访问，覆盖预算和断点、错误响应、恶意成员、改写清单、链接、私人数据、已有目标及重建字节一致性。另在 Windows Python 3.10.11 上将固定成品中的十件 PDF 分离到隔离缓存，仅依靠独立种子的脚本复验和组装，再逐字节比对原 ZIP。

另用仅含 17 个源码输入的干净目录重建。禁止访问网络、PDF 和外部归档文件时，仍能生成与现有种子逐字节一致的 ZIP。23 项的文件清单 `SHA256SUMS` 自身的 SHA-256 为 `29a458302786f2bee3ff19f67b2bdafcec5e7dc18257d84fd5f9d4e5dc342440`。修改教学参考条目后重建会失败，缺原文的模板也过不了实物复验。

2026 年 12 月 15 日还做了一次真实取件。从单独解压的 82,682 字节种子 ZIP 开始，空缓存下载并核验 10 件、37,903,022 字节。离线组包后 28 项、38,069,767 字节，SHA-256 与上方预定值一致。再次以零预算运行，新增载荷为零，10 件均通过复验。种子 ZIP 的 SHA-256 为 `a1e01324449476f811c71a2188f9ac23f585c3c9479b4fffb4a692da54c910b3`。这些结果对应当日锁定的版本，不能保证上游持续可用，分发审核仍未完成。
