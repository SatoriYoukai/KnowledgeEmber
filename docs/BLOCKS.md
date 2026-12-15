# 两地只补一件文件

甲地有一份受损的 KE，乙地有同一件文件。两张盘不用同时接到一台电脑。甲地带走一张需求单，乙地只交回指定的原始数据块。甲地把好块和补回的块拼到一个**全新目录**，复验后才交付这一件。全程可以断网。

例如一件文件有两块各 8 MiB，末尾另有 4 字节。若第 2 块和末块受损，需求单中的块号是 `[1,2]`，从 0 起算。运输只需 8,388,612 字节，恢复盘仍须能写入完整的 16,777,220 字节单文件。若坏的两块内容相同，运输目录中只留一份。

## 交接前

- 两地分别备好可信的 `ke_blocks.py` 和 `ke_integrity.py`，放在同一工具目录。在该目录打开 PowerShell，使用 Python 3.10 或更高版本，无需安装其他包。以下盘符和目录仅作示例。
- 各自从可信记录取得 [ke-integrity-v1 分块清单](INTEGRITY.md)及其 SHA-256。参数 `--sha256` 填的是**分块清单摘要**，请勿填整件摘要、主清单摘要或需求单摘要。不要从受损盘临时生成基准。
- 优先使用同版清单。不同封存版也能补同一件文件，前提是该文件的整件摘要、字节数和分块内容都相同。两端各验自己的清单摘要，各自指定文件的完整相对路径。文件名相同不足以判断版本相同。
- 使用本地独立目录，预先建好各输出的父目录。源目录、分块清单、需求单、运输目录和新目标不得相互包含或重合。不要使用网络路径、链接、重解析点或 `..`。关闭写入程序，执行中不要拔盘、换盘或改动目录。
- 只交接有权提供的资料。需求单不写盘符、文件名、网址、用户名或原盘路径，但文件哈希、大小和坏块位置可能让知道该文件的人认出它。原始块未经加密，可能直接读出内容。只把需求单或运输块交给指定的人，留在本机的清单、工具和日志无需随行。

## 1　甲地开需求单

在清单里找一件需要的文件。用 `/` 分隔，按清单写完整路径。不能选整个目录或通配符。示例中 `T:\交换` 是小盘上已经建好的父目录。

```powershell
$root = 'D:\受损副本'
$inventory = 'C:\凭据\甲.json'
$pin = Read-Host '输入独立记录的甲地分块清单 SHA-256'
$relative = '资料/教材.bin'
$request = 'T:\交换\request.json'
python -I -B .\ke_blocks.py scan $root $inventory --sha256 $pin --path $relative --request $request
if ($LASTEXITCODE -ne 0) { throw '扫描中止，请保留源盘' }
```

`request.json` 必须尚不存在。记下输出中的 `request_sha256`、`file_bytes` 和 `transport_bytes`，通过可信的独立记录把需求单摘要交给乙地，例如另抄在纸上。需求单里的五项固定信息分别为格式 `ke-block-request-v1`、整件 SHA-256、整件字节数、块长 8,388,608 和严格递增的缺块编号。

`ok` 为真表示成功开单。只有 `source_verified` 为真时，所选源文件才完整通过校验。文件缺失时会列出全部块。若只多了尾部字节，可能一块也不用补，仍可用空目录恢复到正确长度。

## 2　乙地先审单，再交块

乙地先独立确认可以提供哪一件文件。用自己的清单、摘要和相对路径，另输入甲地记录的需求单摘要。换电脑后小盘盘符可能变化。

```powershell
$inventory = 'C:\凭据\乙.json'
$pin = Read-Host '输入独立记录的乙地分块清单 SHA-256'
$relative = '资料/教材.bin'
$request = 'T:\交换\request.json'
$ticket = Read-Host '输入甲地另传的需求单 SHA-256'
python -I -B .\ke_blocks.py inspect $inventory $request --sha256 $pin --path $relative --request-sha256 $ticket
if ($LASTEXITCODE -ne 0) { throw '需求单核对失败，请暂停交接' }
```

`inspect` 只读清单和需求单。核对 `indexes`、`file_sha256`、`file_bytes`、去重后的 `unique_blocks` 和 `transport_bytes`。确认同意交出的范围和字节数再继续。命令行允许省略 `--request-sha256`，此时无法验证需求单是否被替换。建议两步都使用独立记录的同一摘要。

```powershell
$donor = 'D:\供件副本'
$blocks = 'T:\交换\blocks'
$budget = Read-Host '输入同意交出的 transport_bytes 字节数'
python -I -B .\ke_blocks.py send $donor $inventory $request $blocks --sha256 $pin --path $relative --request-sha256 $ticket --budget-bytes $budget
if ($LASTEXITCODE -ne 0) { throw '未通过运输块复验，请保留供件盘' }
```

`blocks` 必须尚不存在。目录内只有小写 `<块的SHA-256>.block` 原始文件，每件最多 8 MiB。不要放入需求单、说明、压缩包或其他资料。若 `transport_bytes` 为 0，可直接在甲地准备一个空的专用目录并跳过搬运。乙地只核验指定块，供件文件的其余部分没有经过这次验证。

## 3　甲地重建并复验

用甲地原来的可信清单和相对路径。恢复操作会按现场损坏情况重新找缺口，不从需求单读取任何路径。将预算设为扫描时记下的 `file_bytes`。

```powershell
$root = 'D:\受损副本'
$inventory = 'C:\凭据\甲.json'
$pin = Read-Host '输入独立记录的甲地分块清单 SHA-256'
$relative = '资料/教材.bin'
$blocks = 'T:\交换\blocks'
$new = 'D:\取回第1件'
$budget = Read-Host '输入整件 file_bytes 字节数'
python -I -B .\ke_blocks.py restore $root $inventory $blocks $new --sha256 $pin --path $relative --budget-bytes $budget
if ($LASTEXITCODE -ne 0) { throw '还原没有通过，请保留原件、需求单和运输块' }
```

`$new` 必须尚不存在。成功时退出码为 0，`output_kind` 为 `single-file` 且 `output_verified` 为真。示例输出在 `D:\取回第1件\资料\教材.bin`。程序会重读新文件，逐块核验，并核对文件长度及整件 SHA-256。原盘保持原样。结果只覆盖这一件文件，整盘状态和软件能否运行还需另验。

## 出错时

- 若清单摘要、需求单摘要、文件身份或块内容不符，保留原件，找另一份可信材料。不能凭摘要反推出缺失的字节。不要修改摘要、放宽校验或把未知文件塞进运输目录。
- 若缺块、出现多余块或多余文件，先确认拿对版次和运输目录。现场损坏可能已变，必要时换新文件名重扫，再用新目录取件。不要在唯一副本上删除资料。
- 两端都按逻辑字节检查预算和目标可用空间，另留出目录、文件系统分配和临时元数据空间。确认恢复盘支持这么大的单文件。失败时不要把临时目录当作成品。非 Windows 系统生成需求单需要支持硬链接的本地文件系统，可先在本机开单再原样复制到小盘。
