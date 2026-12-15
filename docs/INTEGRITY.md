# KE 离线验盘与双副本恢复

**接收者在 Windows 上双击 `KE-Verify.exe` 即可验盘，无需安装 Python。** 从可信来源取得工具，另备分块清单和事先记录的 SHA-256。制作清单和跨平台恢复使用 `scripts/ke_integrity.py`，只依赖 Python 3.9+ 标准库。全程无需联网。

| 手头有什么 | 可做的操作 |
|---|---|
| 两份同版目录，缺损可以互补 | 双击 [KE-Recover.exe](RECOVER.md) 按中文提示重建，或使用下方的 Python 命令 |
| 一份受损目录，事先另存过 XOR 校验文件及摘要 | 按[局部纠错说明](PARITY.md)尝试重建，需要 Python，单组多处丢块时会失败 |
| 只够空间存小册或一份文件 | [直接取回](SALVAGE.md)，或借助已保存的 [XOR 纠错件](SALVAGE-XOR.md)取回选中部分。两种方式都只向新目录写入所选内容 |
| 只有受损目录和摘要 | 能定位缺损，不能仅凭摘要补出丢失内容。保留原件，从仍然完好的小册开始阅读 |

先用可信的完好副本建立清单，另存工具、清单及其 SHA-256。摘要可打印或抄录。**从受损盘重新生成清单可能会把损坏当成基准。** 验盘程序与分块清单请存放在待验目录之外，优先使用另一块物理介质。检查程序只能判断目录是否分离。

先关闭使用这些目录的程序，确保建清单和恢复期间没人修改目录、拔盘或换盘。使用本地独立目录，预先建好清单与新目标的父目录。盘符及路径均为示例。

## 只有交接包，没有源码

**已有可信分块清单时，跳过建清单。** 在包含 `check` 文件夹的交接包根目录打开 PowerShell。只想验盘，双击 `check\KE-Verify.exe`，按第 2 节的中文提示操作。要恢复，双击 `check\KE-Recover.exe`，找一份与待救目录属于同一封存版本的副本。两份来源允许有不同的损坏。新目标不得已存在，其父目录必须存在并能容纳完整副本。私人文件要另外保存。

**先认清要查的目录。** 选与分块清单对应的一个成品文件夹。外层交接目录有多个版本，不能整层作为一个版本验收。下面的标志文件即使已经丢失，也要选它原先所在的那一层。

| 版本 | 根目录原有的文件 | 选 `3` 试查一件时可填 |
|---|---|---|
| 随身版、口袋资料夹 | `SHA256SUMS` 和 `core` 文件夹 | `core/KE.txt` |
| 实践资料，含六份 PDF | `SHA256SUMS`、`KE.txt` 和 `pdf` 文件夹 | `KE.txt` 或 `pdf/classic.pdf` |
| 阅读、轻量、社区版 | `release-manifest.json` 和 `guide.html` | `core/KE.txt` |

**只想先查机构原件时**，双击验盘器，按提示输入副本目录、分块清单和可信摘要。若该版收录了 `resources/manuals`，检查范围选 `3`，下一行只填 `resources/manuals`。程序会列出选中的文件数量和清单字节数。请先确认手里的验盘器提供第 3 项，旧版仅支持小册和全部文件。

**另给别人一份新副本时**，选 `4`。这一项专为干净的交接目录设计。如果用新版覆盖旧盘，旧章节可能仍能从文件夹找到。个人笔记、旧缓存和下载残件也可能跟着复制。交接检查发现多余项目时，保留原件，按清单在另一个新目录恢复，另验新目标。不要在唯一的盘上删文件凑通过。

下例用于装有 Python 3.9+、随包带有 `check\ke_integrity.py` 的电脑。先从另一份可信记录核对脚本摘要。按提示输入完整本地路径，不加引号。轻量版清单如 `check\private-rescue-integrity.json`，社区版请选对应清单。两份来源均按上表选同一版的根目录。相近版本的清单不能通用，例如含历史网页和打印稿的口袋资料夹与十份 PDF 重建版。

```powershell
& {
    $scriptFile = '.\check\ke_integrity.py'
    $toolPin = Read-Host '输入事先另存的 ke_integrity.py SHA-256'
    if ($toolPin -notmatch '^[0-9a-fA-F]{64}$' -or (Get-FileHash -LiteralPath $scriptFile -Algorithm SHA256).Hash -ine $toolPin) {
        throw '脚本摘要不符，请换可信工具'
    }
    $first = Read-Host '待救目录'
    $second = Read-Host '另一份同版目录'
    $new = Read-Host '恢复到哪个全新目录'
    $inventory = Read-Host '对应的分块清单文件'
    $pin = Read-Host '输入事先另存的分块清单 SHA-256'
    python -I -B $scriptFile recover $first $second $new $inventory --sha256 $pin
    if ($LASTEXITCODE -ne 0) { throw '恢复未通过，请保留两份原件和错误提示' }
    python -I -B $scriptFile verify $new $inventory --sha256 $pin
    if ($LASTEXITCODE -ne 0) { throw '新副本复验未通过，请保留两份原件' }
}
```

两次都输出 `"ok": true` 才完成。命令失败时不要向半成品补写或覆盖原件。下面的制盘和开发命令从**源码工程根目录**运行。

## 1. 封存时建立分块清单

制作时若已经根据可信的完整配方取得 `expected_manifest_sha256`，用这一盘外值校验发布主清单。具体步骤见制作端源码的 `docs/BUILD.md`。它和下文的分块清单摘要用途不同。

```powershell
$first = 'F:\KE'
$inventory = 'H:\KE-check\blocks.json'
$releasePin = Read-Host '输入可信封存记录中 release-manifest.json 的 SHA-256'
python scripts/ke_integrity.py create $first $inventory --release-sha256 $releasePin
```

核对退出码为 0，单独保管输出中的 `manifest_sha256`。**这个新值是分块清单的摘要**，与传入的主清单摘要不同。首次建基准时没有主清单外部摘要可省略 `--release-sha256`，此时须自行确认整套来源可信。

- 默认只收录 `release-manifest.json` 及其列出的受控文件，逐一核对文件大小和 SHA-256。清单外的个人文件、日志和缓存不参与恢复。生成结果只含相对路径、文件大小、整文件和每个 8 MiB 分块的 SHA-256。末块可以更短。
- 对没有发布主清单的独立资料集，可用 `python scripts/ke_integrity.py create F:\Curated H:\KE-check\curated.json --standalone`。此模式递归收录文件，跳过 `user`、`logs`、`work`、`user-data`、`log`、`.staging`、`.git`、`__pycache__`。事先人工排除其他个人内容。已存在发布主清单时禁止使用该模式。

### 把可信摘要另存到纸上

用制作端的 `scripts/ke_paper.py` 生成一张独立的 A4 验收卡。只要有分块清单和事先记录的摘要，就能在另一台电脑上制作，无需连接原盘。每份清单加一项 `--inventory`，最多六份。还可以用 `--attach` 列出最多三个可信的小文件，例如验盘器、恢复器、其他摘要的附表。每个附件限 64 MiB。以下例子中的日期改成自己的封存日期。

```powershell
$pin = Read-Host '输入另存的分块清单摘要'
$tool = Read-Host '输入另存的验盘程序摘要'
python -I -B scripts/ke_paper.py --edition 2026-12-15 `
    --inventory 轻量版 H:\KE-check\blocks.json $pin `
    --attach H:\KE-check\KE-Verify.exe $tool --out H:\KE-check\card.html
```

卡片只列短标签、清单文件名、项目数、字节数与摘要，不展开源目录和清单条目。使用简短中英文标签与简短英文文件名。程序会检查清单格式、清单与附件的摘要，不会打开载荷。验收卡无法替代原始清单、文件复验或来源核查。

默认只用 Python 标准库。要加二维码，可另取 [qrcode 8.2 纯 Python 包](https://files.pythonhosted.org/packages/dd/b8/d2d6d731733f51684bbf76bf34dab3b70a9148e8f2cef2bb544fccec681a/qrcode-8.2-py3-none-any.whl)，在命令末尾加 `--qr-wheel H:\KE-check\qrcode-8.2-py3-none-any.whl`。脚本离线核对 45,986 字节及 SHA-256 `16e64e0716c14960108e85d853062c9e8bba5ca8252c0b4d0231b9df4060ff4f` 才会从临时副本加载，免安装。二维码只编码同一行的大写 SHA-256，不含网址或命令。

在浏览器打印预览里选 A4 纵向、关闭页眉页脚。先逐项对照可信记录，再打印或另存 PDF。实物上试读一行，两个 32 位字符串按上下顺序连起来。把纸卡和电子清单各留一份在原盘外。卡片、工具和数据同时取自一个陌生来源时，彼此吻合也无法证明来源可信。

## 2. Windows 只读验盘

制作端在 Windows x64 电脑上运行以下命令。脚本使用系统自带的 .NET Framework 4.x C# 编译器，无需管理员权限或下载依赖。默认构建无需 Python，输出为 `.ke\tools\KE-Verify.exe`，不会写入 `package` 或候选包。把这一个文件单独交给持盘人，保留可信的程序来源。接收端需要 Windows 桌面版 .NET Framework 4.5 以上运行环境。

```powershell
.\scripts\build-ke-verify.ps1
```

双击程序，根据中文提示分别输入 KE 副本目录、独立分块清单、分块清单的 64 位十六进制摘要和检查范围。前两项可以将目录或文件拖入窗口。保持介质连接，等到显示最终结果。

| 输入 | 范围 | 通过能说明什么 |
|---|---|---|
| 1 | `core` | 只核对 `core/index.html` 和 `core/KE.txt` 两份小册。缺少任一清单条目就停止。其他文件的内容未查 |
| 2 | `all` | 核对这份清单收录的所有文件。整包清单覆盖发布主清单和受控载荷。清单外文件及物理扇区未查 |
| 3 | `path:相对路径` | 从清单中选出指定的一个文件，或指定目录及其所有子目录下的文件。不能判断模块依赖是否齐全或程序能否运行 |
| 4 | `handoff` | 交接新副本。先核对目录，再检查所有清单项的分块和整文件，最后重新核对目录 |

交接检查只针对所选版本的**成品根目录**，不包括外层导航、校验工具和清单。目录层级和名称大小写须完全相同，额外的空目录、隐藏文件、系统缩略图和个人资料都可能导致停止。程序不会进入多出的目录或显示多出的名称。手册下的旧版 `handbook` 和试编 `trial-references` 两个目录会被拒绝，哪怕旧清单曾收录它们。普通使用中的副本可选 `2` 仅核对清单内容。

交接模式上限为 128 级路径、50 万个文件与目录项。系统无法枚举的长路径会停止检查，可把完整副本放到较短的本地路径再验。它不检查备用数据流、文件系统剩余区域或文件内部有没有私人信息。检查前关掉写入程序，交接时从空白模板重建并人工核对内容。可信清单本身也须经过筛选。

选 `3` 后，从副本根目录开始写相对路径。查一份文件可填 `core/KE.txt`。查整个手册目录可填 `resources/manuals`，不会误选 `resources/manuals-old`。用正斜杠 `/` 分隔，不写盘符、首尾斜杠、反斜杠、通配符或 `..`。匹配时忽略大小写，按清单记录的原始文件名读取。路径必须匹配至少一个清单条目，盘上存在的清单外文件也不能选。无匹配时程序停止并返回 2。

也可以在 PowerShell 中指定检查范围。请根据需要选用其中一条验盘命令。以下从源码工程根目录运行，在离线交接包根目录请把程序路径换成 `.\check\KE-Verify.exe`。路径包含空格时将完整的 `path:相对路径` 用双引号括起。

```powershell
$first = 'F:\KE'
$inventory = 'H:\KE-check\blocks.json'
$pin = Read-Host '输入独立记录的分块清单 SHA-256'
.\.ke\tools\KE-Verify.exe $first $inventory --sha256 $pin --scope core
.\.ke\tools\KE-Verify.exe $first $inventory --sha256 $pin --scope all
.\.ke\tools\KE-Verify.exe $first $inventory --sha256 $pin --scope path:resources/manuals
.\.ke\tools\KE-Verify.exe $first $inventory --sha256 $pin --scope path:core/KE.txt
.\.ke\tools\KE-Verify.exe $first $inventory --sha256 $pin --scope handoff
```

四种范围都会先核对盘外摘要并检查整份 `ke-integrity-v1` 清单结构，再读取选中内容。范围外的文件内容不读，范围外的清单结构错误仍会阻止检查。显示的字节数是选中条目的预期总量，缺件时实际读到的字节数可能更少。程序只读打开文件，按 256 KiB 缓冲区顺序计算 8 MiB 分块和整文件 SHA-256。发现内容异常时列出相对路径、缺件或坏块，块编号从 0 开始。程序不执行被验文件，不在盘内写日志，不自动修复。

只接受本地专用目录和目录之外的普通清单文件。程序按目录层级检查路径，拒绝网络路径、重解析点、硬链接、短路径别名、路径穿越和个人可变目录中的清单条目。请使用完整目录名。检查中途不要更换介质。

退出码 **0** 表示所选范围通过，**1** 表示发现缺件、读取错误、内容或交接目录不符，**2** 表示摘要、命令、清单或路径等条件阻止完成检查。通过仅表示对应文件与可信基准相符，不能证明资料正确或软件可运行。

### Python 备选验盘命令

```powershell
$pin = Read-Host '输入另存的分块清单 SHA-256'
python scripts/ke_integrity.py verify $first $inventory --sha256 $pin
```

Python 验盘检查全部清单项，退出码与 Windows 版一致。结果为 JSON，`bad_chunks` 和 `unreadable_chunks` 从 0 开始编号。多出的文件不会被验盘或恢复。

## 3. 用另一副本恢复至新目录

```powershell
$second = 'G:\KE'
$new = 'I:\KE-recovered'
python scripts/ke_integrity.py recover $first $second $new $inventory --sha256 $pin
if ($LASTEXITCODE -eq 0) {
    python scripts/ke_integrity.py verify $new $inventory --sha256 $pin
}
```

两份来源只读。新目标必须尚不存在，且与来源、分块清单路径互不包含。目标盘需要容纳**完整受控内容**。工具从第一份读取有效块，只向第二份索取缺失、读错或哈希不符的块。可用 `bytes_from_second` 查看第二份提供的有效字节数。两份即使各有损坏，只要每个预期块至少有一份完好，仍可重建。写入临时目录后逐文件重读核对分块及整体哈希，全部通过后才改成目标目录名。

若同一块两份都不可用，换另一份同版副本。单盘纠错、断点续作及整盘丢失时的无副本恢复不在本工具能力范围内。异常断电后可能留下 `.ke-recovery-*` 临时目录，不可当成已验成品。保留原盘，直到新副本独立复验通过。

工具拒绝路径穿越、符号链接、目录联接、文件硬链接和覆盖已有清单或目标。按当前 KE 约束，受控内容连同发布主清单最多 460,000,000,000 字节，单份清单最多 64 MiB。摘要只能检测与可信基准之间的差异。请把副本放在不同物理介质上，另行备份个人数据。现有私有候选的分发限制仍然有效。

## 回归检查

```powershell
python -B -m unittest discover -s tests -p "test_ke_integrity.py" -v
.\scripts\build-ke-verify.ps1 -Test
```

`-Test` 在制作端用 Python 生成临时合成样本，串行运行刚编译的验盘程序。两组测试覆盖跨块损坏、两份互补、同块都坏、读错、目录联接、硬链接、拒绝覆盖、四种验盘范围和 460 GB 清单边界。交接测试另查私人物件、已撤手册、目录被替换和检查前后的缺件。路径范围测试包括相似目录、未选中损坏、非法输入和全清单结构错误。容量测试只生成元数据。实际分发介质及完整候选盘仍需另验。
