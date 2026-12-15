# 主盘丢失前，哪些内容要另存

把成品目录按实际字节分成三组。**先把以后最难原样得到的部分另存到另一块介质。** 有足够空间时，优先保存第二套完整的已验副本。保留包可以少带很多重复数据，但不能保证将来还能连到原站。

| 社区版样本的来源 | 还原后文件数 | 还原后字节数 | 额外保存或重新取得 |
|---|---:|---:|---|
| `stored`，其余来源没有覆盖的内容 | 1,218 | 872,001,419 | 保留 ZIP 为 692,145,029 字节，包含 1,160 种不同内容。包括浙江地图、历史原文、网页与证据、现场编译件、同版主清单和 35B 首片 |
| `archives`，已锁定的原始安装包内的文件 | 264 | 3,509,301,647 | 六件 ZIP 或 TAR.GZ 合计 1,351,427,636 字节。按内容取回 148 种文件，必要时复制到多处 |
| `direct`，可以整件取得的较大原始文件 | 9 | 72,500,593,128 | 1.7B、4B、9B 和视觉件、35B 第二和第三片及视觉件、中文百科和语音模型 |

样本为 2026 年 12 月 15 日个人社区版。**约 2.04 GB 的保留包和六个安装包，能在不读原盘时还原其中 1,482 项。** 另存清单、工具、使用说明和可信摘要。后九项没有包括在这 2.04 GB 内。只剩保留 ZIP 时先取回第一组，仍能打开小册和原文。缺少分片和运行库时不要启动程序。核验第一组不代表全部系统能运行。

完整复原要有相同的 1,491 项，共 76,881,896,194 字节。输出卷需要支持超大文件，另留目录、分配单元和缓存空间。介质容量还需按实际可用字节计算。若只要修一个文件的几处损伤，请改看[离线补块](BLOCKS.md)或[按块取件](RANGES.md)。单个保留包损坏时整体摘要会失败，重要材料应多处保存。

## 先备齐四类记录

1. 制作时已验的 `ke-integrity-v1` 分块清单及盘外 SHA-256。保留包内的配方只引用这份清单，不内嵌它。
2. 保留 ZIP 和它自己的盘外 SHA-256。不要用受损文件重算可信值。脚本将先读完整个 ZIP，再解释配方。
3. 放在同一目录的 `ke_keep.py`、`ke_members.py`、`ke_integrity.py`，Python 3.10 或以上版本，仅用标准库。先核对工具。脚本不执行下载、不运行归档中的程序。恢复时不依赖 Git 或源码仓库。
4. 对应版本的[独立下载包](FETCH.md)、[原始制作计划](PLAN.md)和能另外保留的缓存件。要离线还原全部文件，所有列出的来源都须提前备齐。来自同一物理盘的两个名字不能当成两份备份。

**只在可信的、无人同时写入的本地目录操作。** 清单、保留包、原盘根目录、缓存文件夹和恢复目标互不包含。后两者用不同目录。目标必须尚不存在，父目录现成可写。不要指向盘符根、网络共享、链接、目录联接或硬链接文件。并列缓存用多个 `--cache`，按顺序找第一个同名文件。更早的坏文件会使检查停止，请改用完好的独立缓存。不要改写坏盘。

## 拿到保留包后

在三个脚本所在的文件夹打开 PowerShell。输入完整路径时不加引号。每段都在同一个窗口接着运行。

```powershell
$inv = Read-Host '分块清单 JSON 完整路径'
$pin = Read-Host '事先另存的分块清单 SHA-256'
$keep = Read-Host '保留包 ZIP 完整路径'
$zipPin = Read-Host '事先另存的保留包 SHA-256'
$inputArgs = @($inv, '--sha256', $pin, '--keep', $keep, '--keep-sha256', $zipPin)
$text = python -I -B -X utf8 .\ke_keep.py inspect @inputArgs
if ($LASTEXITCODE -ne 0) { throw '停止，请核对两份独立摘要和文件' }
$info = $text | ConvertFrom-Json
$info | Select-Object capacity_gb,profile,files,bytes,keep_bytes
$info.stored
$info.archives.downloads | Format-Table id, bytes
$info.direct.downloads | Format-Table id, bytes
```

`inspect` 核对清单、保留包整件摘要和分组，不读外部缓存。不可将它作为还原成功的证明。

| 选择 | 需要 | 还原结果 |
|---|---|---|
| `stored` | 保留 ZIP 和独立清单 | 仅保留包覆盖的内容，可先取回小册 |
| `base` | 以上及所有所列安装包 | 前两组，可能缺模型或百科 |
| `all` | 以上及所有直取大件 | 全部受控文件 |

选择范围后，先检查输入。工具只按配方读取内容，不展开整包到磁盘。安装包可能需要读多遍。不同位置要求相同内容时，只保存一份，写出时仍会逐一复查。

```powershell
$scope = Read-Host '填 stored、base 或 all 之一'
if ($scope -cnotin @('stored','base','all')) { throw '范围错误' }
$use = @('--scope', $scope)
if ($scope -ne 'stored') {
    $cache = Read-Host '装有哈希名 .asset 文件的目录'
    $use += @('--cache', $cache)
}
$text = python -I -B -X utf8 .\ke_keep.py check @inputArgs @use
if ($LASTEXITCODE -ne 0) { throw '输入未通过，请保留现场' }
$tested = $text | ConvertFrom-Json
$tested | Select-Object scope,selected_files,selected_bytes,inputs_verified,all_inputs_without_donor
```

`check` 不写出副本。设好预算，选一个尚不存在的目标目录。还原时会再次核对输入、建立暂存目录、复读目标，全部符合所选范围才会改名。若发生故障，保留原件，换新目标再试。

```powershell
$new = Read-Host '尚不存在的新目标目录'
$limit = Read-Host '允许写出的逻辑字节数上限，至少为 selected_bytes'
python -I -B -X utf8 .\ke_keep.py restore @inputArgs @use --out $new --budget-bytes $limit
if ($LASTEXITCODE -ne 0) { throw '未能还原所选范围' }
```

- `output_verified` 只表示新目标中选中的项目通过复读。仅 `all` 能取得 `all_verified`。选 `all` 后仍应另用可信的[验盘器](INTEGRITY.md)执行交接检查，确认没有多余资料。
- 在还有原盘时，可对 `all` 的 `$use` 追加 `@('--direct-root', $original)`，其中 `$original` 为一个含有全部直取件的目录。九件直取内容将全部从该目录按成品相对路径读取，安装包仍从缓存读取。此时 `direct_source` 为 `donor`，`all_inputs_without_donor` 为假。即使所有字节匹配，也没有证明失去原盘后还能取回全部资料。
- `all_inputs_without_donor` 只说明没有指定该来源目录，且从保留包及缓存核过全部内容。工具不推断物理盘是否独立，不判断许可或设备兼容性。已列入清单的普通文件也需人工排查私人信息。

## 缺少下载件时

在 `inspect` 后，使用**已独立核对并解压**的下载包。示例只查看原方案中九件直取文件的计划，不发网络请求。安装包的六个 ID 另由 `$info.archives.downloads.id` 给出。改查安装包时，把本节的 `$info.direct.downloads` 两处都换成 `$info.archives.downloads`。其他版本按读取的结果决定数量。按 ID 选取时不用 `--omit-map-pages`。示例只在本次已选中百科时传镜像选项。

```powershell
$fetch = Read-Host '独立下载包内 ke_fetch.py 完整路径'
$cache = Read-Host '存放已取得 .asset 文件的目录'
$ids = @($info.direct.downloads.id)
if ($ids.Count -eq 0) { throw '没有这组下载，勿省略选择条件' }
$opt = @('--capacity', "$($info.capacity_gb)", '--profile', $info.profile, '--cache', $cache, '--json')
if ($info.wiki_mirror -and $ids -contains 'wikipedia-zh-maxi') {
    $opt += @('--wiki-mirror', $info.wiki_mirror)
}
$text = python -I -B -X utf8 $fetch plan @opt --id @ids
if ($LASTEXITCODE -ne 0) { throw '取件计划未通过' }
$fetchPlan = $text | ConvertFrom-Json
$fetchPlan | Select-Object download_count,download_bytes,remaining_bytes
foreach ($wanted in $info.direct.downloads) {
    $found = @($fetchPlan.downloads | Where-Object { $_.sha256 -eq $wanted.sha256 -and $_.bytes -eq $wanted.bytes })
    if ($found.Count -ne 1) { throw '摘要或字节数不符' }
}
if ($fetchPlan.download_count -ne $ids.Count) { throw '意外取件数' }
```

核清下载包版本、实际来源和可用空间，确认取件范围和预算后，才能运行联网步骤。中途停止，先回到计划核对剩余量。不要用网上找到的同名文件代替锁定内容。

```powershell
$limit = Read-Host '本次允许下载的响应载荷上限，单位为字节'
python -I -B -X utf8 $fetch fetch @opt --id @ids --budget-bytes $limit
if ($LASTEXITCODE -ne 0) { throw '下载未完成' }
python -I -B -X utf8 $fetch verify @opt --id @ids
if ($LASTEXITCODE -ne 0) { throw '缓存未通过' }
```

## 持有原盘时怎样制作

先把原盘按分块清单完整复验，另存可信摘要。使用 `scripts/ke_plan.py --json` 生成的文件，保留 UTF-8 编码，记录其整件 SHA-256。下例在源码的 `scripts` 目录运行，展示社区版的六个官方包。只认清单与取件计划中同 SHA-256 且同长度的文件。小于 128 MiB 的原件即使有直取地址也直接保留。省略阈值时默认 8 MiB。若希望多保存一些，调高阈值或去掉部分安装包。未指定任何安装包时，另存所有未匹配直取件的内容。

```powershell
$inv = Read-Host '对应成品的分块清单 JSON 完整路径'
$pin = Read-Host '独立保存的清单 SHA-256'
$plan = Read-Host '原先保存的 ke_plan.py 计划 JSON'
$planPin = Read-Host '独立保存的计划 SHA-256'
$cache = Read-Host '六件已锁定安装包的哈希名 .asset 目录'
$apps = @('llama-windows-x64-cpu','llama-windows-x64-cuda','cudart-windows-x64',
          'qwen4-llama-windows-x64-cpu','qwen4-llama-windows-x64-cuda','codex-windows-x64-package')
$pick = @($inv, '--sha256', $pin, '--plan', $plan, '--plan-sha256', $planPin,
          '--cache', $cache, '--direct-min-bytes', '134217728')
foreach ($id in $apps) { $pick += @('--archive-id', $id) }
$text = python -I -B -X utf8 .\ke_keep.py plan @pick
if ($LASTEXITCODE -ne 0) { throw '整理来源失败' }
$p = $text | ConvertFrom-Json
$p.stored
$p.archives
$p.direct
```

`plan` 验证指定安装包的实际字节和每个命中项。直取件仅按已核对的计划匹配，不检查网络或缓存里是否还有完整原件。请提前取得需要的直取件。用 `pack` 读取保留组并复核输出。

```powershell
$original = Read-Host '完整成品的根目录'
$zip = Read-Host '写到一个新 ZIP 的完整路径'
$limit = Read-Host '保留组未压缩的去重字节预算，至少为 stored.distinct_bytes'
python -I -B -X utf8 .\ke_keep.py pack @pick --root $original --out $zip --budget-bytes $limit
if ($LASTEXITCODE -ne 0) { throw '保留包未完成' }
```

保存返回的 `keep_sha256`、分块清单摘要和独立的工具摘要。先在别处做一次恢复试验。ZIP 内只按摘要存一份内容，文件名和目录结构要靠独立的分块清单还原。保留原件和许可。整个保留包按个人资料的要求存放，不随源码公开。

归档匹配只读受信任、已锁定的 ZIP 和压缩 TAR 普通文件。每个原始包和单个成员上限均为 2 GiB，包内总量上限 4 GiB，最多 8,192 项。文件名不会用作本地写入路径。遇到不支持的包可以从 `$apps` 去掉该件，重跑计划，多保留对应的原件。
