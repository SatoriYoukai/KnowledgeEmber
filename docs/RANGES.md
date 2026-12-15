# 从原始网址取回单件文件的缺块

手边的模型或百科有几处损坏时，先按[离线补块](BLOCKS.md)为这一件文件生成需求单。**不要让损坏的文件或需求单决定从哪里下载。** 工具只从随版锁定的来源中找原件，校对清单中的完整相对路径、字节数和整件 SHA-256。它只向来源站点请求所选区段。不会把清单、路径、需求单或文件内容上传。对方仍能看到请求来自何处、请求的原件和块范围。

- 仅支持 `assets.json` 中原样保存的十件 GGUF 和 `config/wiki-content-windows-x64.json` 中的中文 ZIM。百科需明确选择同版镜像 `kiwix` 或 `your`。不读全球底图，不解压安装包，不接收自填网址。
- 必须使用**已经独立核对的分块清单和工具**。先前没有留下清单和可信摘要时，请从可信备份核对，或按制作计划另取整件。不能从坏盘现场生成基准。
- 程序用 Python 3.10+ 标准库。使用独立补块工具包时，从解压根目录运行。使用工程源码时，下面的第一行改用 `$tools = '.\scripts'`。保留原来的目录结构。出错立即停止，保留原盘。
- 有另一份完好数据时，可以只用 `ke_blocks.py` 在另一台电脑上导出所需块。两种方式生成的文件相同，恢复时二选一。

## 查一件文件，算出需要多少流量

先断网核对这一步。指定专用的、与原盘及目标分离的工作目录。每件文件各用一个需求单和独立补块目录。路径用原分块清单中从根目录起的相对名称，分隔符为正斜杠。按提示填写时不加引号。

```powershell
$tools = '.\check'
$src = Read-Host '受损 KE 根目录'
$inv = Read-Host '事先保存的分块清单路径'
$pin = Read-Host '独立保存的分块清单 SHA-256'
$file = Read-Host '一件 GGUF 或 ZIM 的相对路径'
$req = Read-Host '新需求单的完整路径'
$folder = Read-Host '这件文件专用的补块目录，父目录已存在'
$opt = @('--sha256', $pin, '--path', $file)
$net = @()
if ($file.EndsWith('.zim')) { $net = @('--wiki-mirror', 'kiwix') }
python -I -B -X utf8 "$tools\ke_blocks.py" scan $src $inv @opt --request $req
if ($LASTEXITCODE) { throw '扫描失败' }
$info = python -I -B -X utf8 "$tools\ke_ranges.py" plan $inv $req $folder @opt @net
if ($LASTEXITCODE) { throw '来源、版本或需求单核对失败' }
$plan = $info | ConvertFrom-Json -ErrorAction Stop
$plan | Format-List path, source, file_bytes, requested_count, distinct_blocks, remaining_bytes, request_sha256
```

检查 `source` 是所选文件的公开地址，并将 `request_sha256` 与扫描回执对应。若 `source_verified` 为真，原文件已通过，无需继续。报告中的 `remaining_bytes` 指仍需取回的去重块总字节数。整件缺失时，所需流量可能接近下载整件。恢复到新目录需要另留 `file_bytes` 的空间。

## 确认愿意联网后，再取件

```powershell
$budget = Read-Host '允许的本次响应载荷上限，填字节整数'
python -I -B -X utf8 "$tools\ke_ranges.py" fetch $inv $req $folder @opt @net --request-sha256 $plan.request_sha256 --budget-bytes $budget
if ($LASTEXITCODE) { throw '取件未完成，请保留现场' }
```

- 复核需求单摘要和已有块后，逐个请求精确的 HTTPS 字节范围。每块最多 8 MiB。只接收匹配的 206 区段，再核对块的长度和 SHA-256，通过后写入新文件。服务器返回整件、错误范围、编码响应或超出认可范围的跳转时，停止取件。不会自动重试、切换镜像、更新摘要或回退整件。
- 预算约束本次请求的区段数据，不包括协议、重定向、已经发生的失败和重试流量。每次重试前重新 `plan`，根据剩余预算决定是否继续。严格只复用该需求中已验的块。目录有损坏文件、其他块或任何多余项时请另建新目录，避免混用。
- 从可信的独立副本或另一个允许的镜像取得同一块，也需要按原清单核对。保留初始的工具和清单，不能以改写已知摘要解决下载失败。

## 写出新的单件并复验

```powershell
$new = Read-Host '未使用的输出目录，父目录需存在'
python -I -B -X utf8 "$tools\ke_blocks.py" restore $src $inv $folder $new @opt --budget-bytes $plan.file_bytes
if ($LASTEXITCODE) { throw '未能重建，请保留所有原件并重新扫描' }
```

只有返回 `output_verified` 为真才表示重建的单件通过逐块及整件复验。新文件保留相对路径，不会原位覆盖。单个分片通过不代表三片齐全、模型可用或整盘合格。处理多件时各建独立的新目录。发送者或接收者不能根据本步骤判断第三方内容可否传播。

## 实物演练能覆盖什么

2026 年 12 月 15 日，对照已全量验过的社区版清单。可按整件哈希、文件名和长度与这两类原件匹配的有 72,023,939,193 字节，占该版总量约 93.7%。这个数字只代表来源匹配，不保证所有站点都能在任意时刻按范围取件。

- [Qwen4 第一片](https://huggingface.co/ggml-org/Qwen4-35B-A3B-GGUF/tree/3491e7cd686ae33d406931faf76db98fc6cb9c06)共 10,948,032 字节。改坏试验副本的尾块后，给出比需求少一字节的预算时未取件。按计划重取 2,559,424 字节，与离线方式从另一盘读出的内容完全相同。两种方式均能复原整件，另用 Windows 工具核对通过。对已取回的目录给出零字节预算，没有新增传输。
- [Kiwix 同版百科镜像](https://mirror.download.kiwix.org/zim/wikipedia/)只另取了最后的 780,153 字节，并与已验原件同一范围对照。没有为这项抽样重制整部百科。

两个测试的来源和输出均独立。损坏的是另建的试验文件。网络中断、物理坏扇区和断电仍可能使实际恢复失败。
