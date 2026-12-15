# 用一份受损副本和原有 XOR 取回小册或指定资料

电脑放不下整套 KE 时，可以只把需要的文件取到另一个新目录。**写出预算按选中文件合计。** 程序要先读完整份外部 XOR 校验文件，再尝试直接读取所选内容。遇到缺损，可能还要从原盘读取同一逻辑块或同组的其他清单项。只有选中文件会写入新目录。

如果没有预先封存的 XOR，或希望严格只读所选文件，请先用[普通局部取回](SALVAGE.md)。它能取回完好的项目，另有同版副本时也可逐块互补。需要修复整盘时请看[完整 XOR 恢复](PARITY.md)。

## 开始前

- 准备与该版本相符的 `ke-integrity-v1` 分块清单、原有 `ke-xor-v1` 校验文件，以及**事先独立保存的两项 SHA-256**。一项对应原始分块清单，另一项对应完整 XOR 文件。不要从受损目录重新制作基准，不要用刚算出的摘要代替封存记录。
- 准备 Python 3.10 或更高版本。把可信的 `ke_salvage_xor.py`、`ke_salvage.py`、`ke_parity.py`、`ke_integrity.py` 放在同一个干净目录，按独立交接记录核对四个脚本。不依赖 Git、网络、管理员权限或其他 Python 包。
- 来源、目标、清单和 XOR 文件须各自独立，使用本地路径。新目录的父目录要已经存在且可写，建议选另一块健康介质。关闭写入程序，操作期间不要换盘、改文件或让其他程序使用目标目录。
- XOR 可能包含可还原的原文信息，请按原资料的隐私和许可要求保管。只用已排除私人内容的可信清单。工具无法靠摘要辨别某份已收录文档内部的私人信息。

## 1. 不插受损盘也能查看计划

实践资料单独成册时没有 `core` 文件夹。把下方的 `$scope = 'core'` 改为 `$scope = 'path:KE.txt'`，要取装好的范例 PDF 则填 `$scope = 'path:pdf/classic.pdf'`。若用的是口袋资料夹整份清单，实践册文字的路径为 `path:practice/KE.txt`。

以下 PowerShell 命令在**包含四个脚本的交接包根目录**运行，脚本放在 `check` 下。使用源码时把 `$tool` 换成 `'.\scripts\ke_salvage_xor.py'`。若手头只有四个脚本，在它们所在的目录把 `$tool` 设为 `'.\ke_salvage_xor.py'`。按提示输入路径时不加引号。

```powershell
$tool = '.\check\ke_salvage_xor.py'
$inventory = Read-Host '分块清单的完整路径'
$pin = Read-Host '封存时另存的分块清单 SHA-256'
$scope = 'core'
$raw = python -I -B -X utf8 $tool plan $inventory --sha256 $pin --scope $scope
if ($LASTEXITCODE -ne 0) { throw '计划未通过，请检查清单、摘要和范围' }
$plan = $raw | ConvertFrom-Json
$plan.entries | Format-Table path, bytes
$plan | Select-Object scope, files, bytes, parity_bytes
```

`plan` 只读取分块清单，先核对可信摘要和整份清单结构。它不会打开原盘或 XOR，此时 `parity_verified` 和 `output_verified` 都为 `false`。`bytes` 是所选文件合计，`parity_bytes` 是外部 XOR 应有的大小。校验文件可以留在原来的独立介质上。

| `$scope` | 选中范围 |
|---|---|
| `core` | 默认取回 `core/index.html` 与 `core/KE.txt`，两项都必须收录 |
| `path:core/KE.txt` | 只取文字小册 |
| `path:resources/manuals` | 取手册目录及其子目录内的清单项，不会选中 `manuals-old` |
| `path:resources/manuals/originals/cdc-104068.pdf` | 只取一份原文，请先按目录计划核对本版文件名 |

更换范围时，改写 `$scope` 并重跑计划。相对路径从 KE 根目录开始，用正斜杠分隔，不加首尾斜杠、盘符、通配符或 `..`。匹配时忽略大小写，最终读写都使用清单中的原始路径。拒绝空选择和未收录文件。

## 2. 确认预算，再取回

在同一个 PowerShell 窗口运行。输入[该版本的根目录](INTEGRITY.md)。随身版、口袋资料夹和实践资料选原先有 `SHA256SUMS` 的那一层。阅读、轻量和社区版选原先有 `release-manifest.json` 的那一层。预算请填整数，至少为计划列出的 `bytes`。另留文件系统目录、分配单元等开销。工具只暂存一份所选文件，复读通过后在同一父目录下改名。

```powershell
$first = Read-Host '受损 KE 根目录'
$new = Read-Host '尚不存在的新目标目录'
$xorFile = Read-Host '与清单配套的 XOR 文件完整路径'
$xorPin = Read-Host '封存时另存的 XOR 文件 SHA-256'
$budget = Read-Host '允许写出的文件字节总数上限，填整数'
$raw = python -I -B -X utf8 $tool take $first $new $inventory $xorFile --sha256 $pin --parity-sha256 $xorPin --scope $scope --budget-bytes $budget
if ($LASTEXITCODE -ne 0) { throw '取回未通过，请保留原件并查看错误' }
$result = $raw | ConvertFrom-Json
$result | Format-List
```

退出码为 0 且 `output_verified` 与 `parity_verified` 都为 `true` 后，打开新目录中的所选文件。例如默认小册仍在 `core/KE.txt` 和 `core/index.html`。`selected_only` 为 `true` 表示结论只覆盖所选项目。其他内容、依赖是否齐全、软件能否运行及分发资格均未验证，局部取回的目录不能当成整份发行版。

| 输出字段 | 含义 |
|---|---|
| `files`、`bytes` | 取回的文件数和内容总字节数 |
| `source_read_bytes` | 读取受损副本实际返回的字节总数，包括重读和用于修复的其他清单项 |
| `unselected_read_bytes` | 上一项之中，来自未选清单项的字节数 |
| `parity_read_bytes` | 读取 XOR 的字节总数，含完整预检和按需重读的索引表、校验组 |
| `repaired_blocks` | 实际通过 XOR 重建的逻辑块数，一个块可能覆盖多个选中文件 |
| `reconstructed_bytes` | 从重建块取出的所选字节数，其中可能有本来就完好的部分 |

读取统计按程序拿到的文件字节计算。操作系统预读、设备重试等物理读盘开销另计。预算限制选中文件的大小，不限制读取量。

## 哪些损坏能取回

1. 预算和空间通过后，程序先检查完整 XOR 的长度、文件头、绑定的分块清单摘要与外部 XOR 摘要。即使只取一个文件，预检也要读完所有校验数据。预检时保留索引表和各组的摘要，后续只按需重读并核对使用到的部分。
2. 对所选文件，先试读清单中的 8 MiB 分块并核对 SHA-256，末块可更短。完好的分块直接写出。读取失败或内容不符时，按[原格式](PARITY.md#文件格式与修复边界)定位最多 256 KiB 的逻辑块。文件边界可能落在块内。
3. **每组最多补一个坏逻辑块。** 要重建该块，最多读取其余 15 个同组逻辑块。每块都须与可信索引相符。只有需要重建的组才参与计算，其他组的缺损不影响完好选择。相邻选中文件若共享一个重建块，可以复用计算结果。只写出选中区间，其他内容留在内存中。清单中的空文件须在原盘上确实存在且为空。
4. 程序不枚举源目录。它按清单限定读取范围，拒绝私人可变目录、链接、重解析点、硬链接、路径重叠与已有目标。最后复读所有暂存文件，核对原始清单的大小、分块和整文件 SHA-256，确认暂存目录只含选中项后才使用新目录名。

如果需要重建的同组另有缺块、原始摘要不符或目标复读失败，退出码为 2。保留输入，改选完好的文件，或寻找另一份同版副本。若断电后留下 `.ke-salvage-xor-*` 目录，请勿把它当作成功结果。

## 社区版隔离演练

用约 76.88 GB 社区版的封存清单和配套 XOR 做过一次隔离演练。临时来源只保留经过独立复验的 `models/ggml-small.bin`（487,601,967 字节）和模拟私人文件，两个小册文件和其他清单项都缺失。所选两件共用逻辑块 36。此次使用已有的 XOR，未在目标盘上创建整套副本。

| 项目 | 观察结果 |
|---|---:|
| 35,216 字节预算 | 拒绝写出 |
| 35,217 字节预算 | 成功取回 2 件，共 35,217 字节 |
| XOR 文件大小 | 4,814,508,893 字节 |
| XOR 读取量，含按需复核 | 4,814,791,504 字节 |
| 受损副本读取量 | 3,931,965 字节，共 15 段 |
| 重建逻辑块 | 1 块 |

原输入未变，取回文件与封存原件逐字节相同，通过了独立 Windows 验盘器的 `core` 检查。本轮是隔离目录中的模拟缺失，未模拟实际坏扇区、介质掉线或断电。不同版本的小册大小、同组文件和读取量可能不同，需用对应清单重新计划。

源码工程根目录可用 `python -B -X utf8 tests/test_ke_salvage_xor.py -v` 运行小型合成测试，涵盖跨文件、8 MiB 边界、尾块补零、同组多损、伪造摘要、私人路径、链接、暂存复读及脱离仓库的四脚本命令行。
