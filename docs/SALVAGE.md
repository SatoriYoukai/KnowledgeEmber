# 空间不足时，只取回还能读的文件

只有一份受损的 KE，电脑也只剩几十 MB 空间时，先试两份小册。程序会保留原来的相对路径，成功后可以直接打开新目录里的 `core/KE.txt` 或 `core/index.html`。若其中一份损坏，可以单独取回另一份。也可以选一份原文或整个资料子目录。

**成功只表示选中文件与可信清单相符。** 其他文件、目录外的依赖、程序能否运行和内容是否适用都没有检查。不要将局部结果标成完整发行版或交给别人当作整盘副本。

## 先看需要多少空间

准备 Python 3.10 以上版本、两个放在一起的可信脚本 `ke_salvage.py` 和 `ke_integrity.py`、对应版本的 `ke-integrity-v1` 分块清单和事先另存的清单 SHA-256。无需联网、安装第三方包或取得仓库权限。先通过独立记录核对两个脚本的来源和摘要。清单与摘要请使用封存时的记录，不能用受损盘重建基准，也不能用 `release-manifest.json` 或工具本身的摘要代替清单摘要。

以下 PowerShell 命令在**两个脚本所在的目录**运行。使用源码时进入 `scripts`，使用带有这两个文件的交接包时进入 `check`。此时可暂不连接受损盘。输入路径时不加引号。

**实践资料单独成册时没有 `core` 文件夹。** 把下方的 `$scope = 'core'` 改为 `$scope = 'path:KE.txt'`，要取装好的范例 PDF 则填 `$scope = 'path:pdf/classic.pdf'`。若用的是口袋资料夹整份清单，实践册文字的路径为 `path:practice/KE.txt`。

```powershell
$inventory = Read-Host '独立保存的分块清单完整路径'
$pin = Read-Host '事先另存的分块清单 SHA-256'
$scope = 'core'
$raw = python -I -B -X utf8 .\ke_salvage.py plan $inventory --sha256 $pin --scope $scope
if ($LASTEXITCODE -ne 0) { throw '计划失败，请先核对清单、摘要和选择范围' }
$plan = $raw | ConvertFrom-Json
$plan.entries | Format-Table path, bytes
$plan | Select-Object scope, files, bytes
```

`plan` 只读清单。它会先核对清单摘要，检查**整份**清单结构，再显示选中项的路径、数量和总字节。此时 `output_verified` 为 `false`，文件能否读出还未知。如需换范围，改写 `$scope` 后重新运行上面的计划命令。

| `$scope` 的值 | 会取回什么 |
|---|---|
| `core` | 默认只取 `core/index.html` 与 `core/KE.txt`，两项都必须收录 |
| `path:core/KE.txt` | 只取文字版小册 |
| `path:resources/manuals` | 取手册目录及各级子目录中清单收录的文件，不会选中 `manuals-old` |
| `path:resources/manuals/originals/cdc-104068.pdf` | 只取这一份原文。请先用目录计划核对本版是否有此路径 |

从 KE 根目录开始写相对路径，分隔用正斜杠 `/`。不加盘符、开头或末尾的斜杠，不使用反斜线、通配符和 `..`。匹配时忽略大小写，读写都使用清单里的原始名称。空选择、没有匹配项和私人目录会停止操作。

## 取回到一个新目录

连接受损盘，输入[该版本的根目录](INTEGRITY.md)。随身版、口袋资料夹和实践资料选原先有 `SHA256SUMS` 的那一层。阅读、轻量和社区版选原先有 `release-manifest.json` 的那一层。选择一个**尚不存在**的目标目录，父目录必须已经存在且可写。建议把目标放在另一块健康介质上。预算限制的是所选文件合计的逻辑字节数，最少需要计划中的 `bytes`。请额外预留目录、文件系统分配单元和其他程序所需的空间。程序在目标旁暂存所选文件，复读后改名，不会再存一份完整副本。

```powershell
$first = Read-Host '受损 KE 根目录'
$new = Read-Host '取回到哪个全新目录'
$budget = Read-Host '允许取回的文件字节总数上限，填整数'
$raw = python -I -B -X utf8 .\ke_salvage.py take $first $new $inventory --sha256 $pin --scope $scope --budget-bytes $budget
if ($LASTEXITCODE -ne 0) { throw '取回失败，请保留原件，查看下方的重试办法' }
$result = $raw | ConvertFrom-Json
$result | Select-Object scope, files, bytes, selected_only, output_verified, chunks_from_second, bytes_from_second
```

退出码为 0 且 `output_verified` 为 `true` 时，才可使用新目录里的选中文件。`selected_only` 为 `true` 表明结论只覆盖所选范围。程序只读打开选中文件，不扫描源目录，不读取或复制清单外的私人笔记、日志、缓存和多余文件。它也不会自动补上其他依赖。若源文件尾部混入了多余字节，只取清单规定长度并核对摘要。

## 某一块读不出时

- **只有一个来源**时，块损坏或丢失就会停止，错误会指明文件和从 0 开始编号的块。摘要不能补出数据。改选另一份健康文件，重跑计划，再取回到未使用的目标。例如把 `$scope` 改成 `'path:core/KE.txt'`。
- **另有同版副本**时，可给 `take` 加上 `--second`。只有第一份缺件、读错或分块不符时，才尝试另一份的对应块。两份在不同位置损坏时仍有机会成功。下例沿用已经确认的范围和预算。

```powershell
$second = Read-Host '另一份同版 KE 根目录'
$new = Read-Host '取回到哪个全新目录'
python -I -B -X utf8 .\ke_salvage.py take $first $new $inventory --sha256 $pin --scope $scope --budget-bytes $budget --second $second
if ($LASTEXITCODE -ne 0) { throw '两份来源仍未取回所选内容，请保留原件' }
```

两份都无法提供有效块时不会发布目标。清单中长度为 0 的文件也要求至少一份来源确有该空文件。程序按 8 MiB 分块校验，末块可以更短。写入时核对整文件 SHA-256，所有写入结束后重读暂存文件，逐件核对长度、分块和整文件摘要，再核对目录中只有所选项。失败时退出码为 2。断电后若有 `.ke-salvage-*` 临时目录，请保留原件重新操作，不要使用临时目录里的内容。

只使用彼此独立的本地目录，清单必须在来源和目标之外。程序拒绝重叠、链接、重解析点、硬链接和已存在的目标。使用期间关闭写入程序，避免其他人修改目录或更换介质。可信清单本身须已排除私人资料，摘要无法判断一个已收录文件内部有没有个人信息。

需要重建整盘时请另看[完整恢复说明](INTEGRITY.md)。这两个脚本的合成测试可在源码工程根目录用 `python -B tests/test_ke_salvage.py -v` 运行。测试包含独立双脚本运行、只读所选项、坏块互补、预算检查、目标碰撞和复读失败。

## 只读原盘试用

2026 年 12 月 15 日，将两个脚本复制出工程，按真实社区版 1,491 项清单只取小册两项，共 35,217 字节。另选 `path:resources/manuals`，取回 31 项、4,200,483 字节。两次都在另一块盘另建目录，用 Windows 验盘器独立核对选中范围。

还用实践版的 `pdf/classic.pdf` 制作了两份试验副本，放在不同物理盘上，各自改坏一个不同的块。仅第一份时按预期失败，正式目标不存在。给出第二份后，从中读入 8,388,608 字节。重新得到的 20,330,729 字节与原始 PDF 一致。Windows 复验也通过。两份损坏的来源在恢复过程中保持不变，试验中的私人目录没有被复制。没有模拟真实硬件故障或带电拔盘。
