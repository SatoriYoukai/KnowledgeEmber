# 从两份受损副本恢复一份新 KE

**在 Windows 上双击 `KE-Recover.exe` 即可操作。** 只需这一个可信程序，不用安装 Python、联网或申请管理员权限。适用于 Windows 桌面版 .NET Framework 4.5 及以上环境。只读检查请用单独的 [KE-Verify.exe](INTEGRITY.md)，验盘器不执行恢复。

## 开始前

1. 找到同一版 KE 的两份来源目录，以及从可信完好副本制作的 `ke-integrity-v1` 分块清单和另存的 64 位 SHA-256。取用的是**分块清单的摘要**。发布主清单、模型文件或恢复程序本身的摘要不能代替它。不要在损坏后用损坏的文件重建基准。有关清单制作请看[封存说明](INTEGRITY.md)。
2. 准备一个尚不存在的目标目录，先建好它的上层目录。目标要能容纳清单内整套文件。程序会检查可用字节数的下限，请另为文件系统开销和其他写入留出余量。大型文件需要支持相应单文件大小的文件系统。
3. 将来源、清单和目标放在互不包含的路径下。优先使用不同的物理介质。程序能检查路径分离，无法确认物理盘独立。停掉会改动这些路径的程序，保持介质连接。使用本地专用目录和完整名称，避开网络盘、链接、挂载目录、短名和盘符根目录。
4. 双击程序，按提示输入第一份、第二份、全新目标、独立分块清单、可信摘要。可将已有文件或目录拖入窗口。看到“恢复并复读通过”后再使用目标目录。重连目标介质并用独立验盘器做全量检查，期间保留原件。

## 命令行

**拿到离线交接包时，在含有 `check` 文件夹的交接包根目录打开 PowerShell。** 恢复工具位于 `.\check\KE-Recover.exe`，独立验盘工具位于 `.\check\KE-Verify.exe`。未使用命令行时，可直接在 `check` 里双击对应程序。交接包不需要源码仓库。

如果从源码工程根目录操作，按文末说明构建后，把下文的两处程序路径分别换成 `.\.ke\tools\KE-Recover.exe` 和 `.\.ke\tools\KE-Verify.exe`。

以下是示例路径，请替换成实际位置。工具和清单在待处理目录之外。命令最后的 `--json` 供 Agent 或脚本使用，省略后显示中文进度。

```powershell
$first = 'J:\第一份'
$second = 'K:\第二份'
$target = 'L:\恢复\全新副本'
$inventory = 'M:\校验\blocks.json'
$pin = Read-Host '输入另存的分块清单 SHA-256'
$result = & .\check\KE-Recover.exe $first $second $target $inventory --sha256 $pin --json
$code = $LASTEXITCODE
if ($code -ne 0) { throw "恢复未完成，退出码 $code。$result" }
$report = $result | ConvertFrom-Json
if (-not $report.ok) { throw '恢复结果未确认，请保留原件。' }
$report
```

重新连接目标盘后，先确认盘符和目标路径，再运行独立检查。

```powershell
.\check\KE-Verify.exe $target $inventory --sha256 $pin --scope all
if ($LASTEXITCODE -ne 0) { throw '复验未通过，请保留原件并检查介质。' }
```

| 退出码 | 含义 | 下一步 |
|---|---|---|
| 0 | 全部重建、复读和目录发布成功 | 保留原件，另用验盘器复核 |
| 1 | 两份来源都缺同一有效块、整件哈希不符或目标复读内容不符 | 查找同版其他副本，确认清单基准和目标介质 |
| 2 | 命令、可信摘要、清单结构、路径、空间、写入或其他错误阻止完成 | 按错误检查条件，使用全新目标重试 |

`--json` 在正常结束时输出一行 UTF-8 JSON。程序被终止或系统断电时可能没有输出。自动化先检查退出码，只有退出码为 0 且 `ok` 为真才能使用新目标。`files`、`bytes` 是清单预期量，`files_verified` 是复读通过项数，`chunks_from_second`、`bytes_from_second` 统计采用的第二份数据。`manifest_sha256` 回显输入值，失败时不能当作通过证明。失败详情查看 `error`、`path`、`chunk` 和 `incomplete_directory`，块编号从 0 开始。旧版 Windows PowerShell 若显示乱码，可在调用前设置 `[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)`。

## 恢复过程和边界

- 先用独立摘要检查分块清单，然后验证全部结构、大小、路径和冲突。与验盘器共享同一套解析器。清单最多 64 MiB，受控文件合计最多 460,000,000,000 字节。路径遇到目录联接、重解析点、文件硬链接或别名会停止。
- 仅处理清单条目。已知个人或临时路径会被拒绝，包括任意层的 `user`、`logs`、`work`、`log`、`user-data`、`.staging`、`.ke`、`.git`、`__pycache__`、`.ssh`、`.gnupg`、`.aws`、`.env`、`.env.*` 和 `.ke-recovery-*`。程序无法识别普通文件名下的私人内容，制作分块清单前仍需审查名单。
- 两份来源只读打开，先读第一份的每个 8 MiB 块，末块可短。仅当缺块、读取失败或哈希不符时才读取第二份的对应块。每个块达到预期长度和 SHA-256 才能写入。按清单截去多余尾部，空文件可由清单直接重建。数据缓冲复用一个 8 MiB 块，另需路径集合和当前文件摘要等元数据的内存。
- 只在目标同级新建随机名 `.ke-recovery-*` 临时目录。各文件写完核对整文件 SHA-256 并请求刷新到介质。整套完成后重新打开临时目录内的每个文件，独立复读长度、各块和整件。清单摘要、文件数及目录计数通过后才在同一文件系统内改名。若目标已出现，程序拒绝覆盖或合并。
- **失败或中断留下的临时目录不能当成完整副本。** 程序不会递归删除、接管或续写它。确认恢复进程已退出、目录确由本次操作创建且没有其他所需内容后，再自行处理。请勿运行里面的程序。两份都缺同一块时需要第三份资料。
- 操作基于可信且静止的本地文件系统。目录句柄、复读和改名不能抵御任意并发恶意修改，也无法保证突然断电时硬件缓存和文件系统元数据的物理持久性。断电或拔盘后，即使看到目标目录也应重新全量验盘。只恢复文件内容，不复制权限、时间戳、备用数据流及清单外的目录或个人资料。现有分发限制不变。

## 制作端构建与回归

在 Windows x64 的普通 PowerShell 窗口，从源码仓库根目录执行。系统自带的 .NET Framework 4.x C# 编译器会将 `src/KeVerify/Inventory.cs`、`src/KeVerify/SafePath.cs` 和 `src/KeRecover/` 编入单文件 `.ke/tools/KE-Recover.exe`。构建不调用验盘器或下载依赖。交付时另存可信的程序摘要。

```powershell
.\scripts\build-ke-recover.ps1
Get-FileHash -LiteralPath .\.ke\tools\KE-Recover.exe -Algorithm SHA256
```

可选的 `-Test` 只在制作端使用 Python 3.9+ 生成临时合成样本。测试涵盖两份互补、同块缺失、中文交互、只读源、目录和文件链接、名单限制、容量边界、进程中止、写后篡改、额外文件及发布前目标被占用。460 GB 用例只构造清单，不创建对应大小的文件。进程中止测试不等于物理断电测试。

```powershell
.\scripts\build-ke-recover.ps1 -Test
```
