# 这份盘实际附了哪些文件

v0.3 的[第三方组件总索引](../THIRD-PARTY.md)和 [LICENSE](../LICENSE) 由 `ke_builder.py assemble` 写到盘根。对 schema 2 成品，按[制盘说明](../AGENT-START.md)用 `ke_builder.py verify` 和独立保存的发布清单摘要复验。

`ke_notices.py` 单独核对已有可信盘外分块清单（`ke-integrity-v1`）的副本。它接受以下两份锁定的索引，不能把发布清单直接当作分块清单。

| 索引 | 本地引用 | 不同附件 | 核对范围 |
|---|---:|---:|---|
| v0.3 | 1 | 1 | 根 `LICENSE` 必须列入清单，并与独立锁定的 4,054 字节原文一致。7 个外部链接不访问、不计数。 |
| v0.2 | 98 | 97 | 只读清单列出的附件。两处 CUDA 声明指向同一件文件。 |

旧版索引里的许多链接指向制盘以后才有的附件。小版本也保留总索引，因此不能根据一行说明、一个许可文件或一个界面就认定某个模型、引擎或资料库已安装。

例如，轻量版可以看到 CUDA、多个模型及 OCR 的声明，但这份清单里只有 1.7B 正文权重和纯 CPU 运行器。社区版保留了 27B 的许可，没有它的正文权重。阅读版有识字和地图所需的文件，没有生成式模型。实际能力仍需在目标设备试用。

## 只检查索引与附件

若拿到含有 `check` 的个人交接目录，在有首页的根目录打开 PowerShell。先按独立记录核对附表，再按表核对 `check/ke_notices.py` 和 `check/ke_integrity.py`。下例只读，不会改写已有的本版导航。轻量版把命令里的两处 `reader` 都换成 `rescue`，另取该版分块清单摘要。

```powershell
$pin = Read-Host '输入阅读版盘外分块清单 SHA-256'
python -I -B .\check\ke_notices.py --root .\KE-v0.2-reader --manifest .\check\private-reader-integrity.json --sha256 $pin
```

用可信的同版工程，或只复制 `scripts/ke_notices.py` 与 `scripts/ke_integrity.py` 到一个单独目录。先核对两份脚本，从可信盘外记录另取分块清单 SHA-256。下面的例子在仓库根目录运行，假定待验目录放在 `incoming`，独立分块清单放在 `checks`。工具需 Python 3.10 或更高版本的标准库。

```powershell
$pin = Read-Host '输入盘外分块清单 SHA-256'
$selection = '--root','incoming/KE-v0.2-reader','--manifest','checks/private-reader-integrity.json','--sha256',$pin
python -I -B scripts/ke_notices.py @selection
```

省略 `--out` 时只读，输出 JSON。先检查退出码是否为 0。脚本先验分块清单，再核对索引和本版列入的每个附件的大小、分块与整件摘要。清单里有，但实际缺失或改动，检查失败，不发布导航页。标为 `not_listed` 的路径没有写入这份清单，脚本不会尝试打开它。不能用这份结果判定目录干净或整盘完好。

```powershell
python -I -B scripts/ke_notices.py @selection --out incoming/阅读版附件.html
```

HTML 只能新建在受控目录的同一层。文件内包含该目录的末级文件夹名，使用中性名称。保留原始总索引，和本版附件导航一起读。页面只给已核对的根 `LICENSE`、TXT、Markdown 和 JSON 文本提供相对链接。其他类型给出路径，不执行脚本、打开站点或解压归档。换目录名或重新制盘后要重新生成。

## 怎么读报告

| 字段 | 覆盖范围 |
|---|---|
| `checked_links` | 已复验附件在总索引里出现的本地链接次数。 |
| `checked_attachments`、`checked_attachment_bytes` | 实际复验的不同附件及字节之和，不包括总索引本身。 |
| `not_listed` | 总索引中本版清单没有列出的不同目标。选装组件可以不在本版。 |
| `inventory_markers` | 只对照固定文件名。Qwen4 35B 在新版索引按双分片、旧版按三片核对。缺片时区分部分列入与全部未列入。未逐件核验这些模型和数据。 |
| `references` | 每个附件的名称、组别、路径、清单状态及已核对内容的摘要。 |

下表是 2026 年 12 月 15 日在三份 v0.2 个人候选物上的历史复验记录。链接数与文件数分别统计。

| 版本 | 已核对的引用 | 不同附件 | 附件字节 | 未列入该版的不同附件 |
|---|---:|---:|---:|---:|
| 阅读版 | 32 | 32 | 463,530 | 65 |
| 轻量版 | 16 | 15 | 253,889 | 82 |
| 社区版 | 98 | 97 | 28,058,902 | 0 |

本检查只覆盖总索引的本地链接。正文里没有做成链接的文件名、独立目录里的署名、许可条件、实际安装依赖和运行情况仍须分开核对。公开分发状态保持 `distribution_blocked`。交接前还要做[完整验盘](INTEGRITY.md)和[实物演练](HANDOFF.md)。
