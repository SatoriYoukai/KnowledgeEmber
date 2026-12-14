# KE 离线验盘与双副本恢复

`scripts/ke_integrity.py` 只依赖 Python 3.9+ 标准库。全程无需联网。先用可信的完好副本建立清单，另存脚本、清单及其 SHA-256 摘要。摘要可打印或抄录。**从受损盘重新生成清单会把损坏当成基准。**

以下 PowerShell 命令在工程目录运行。盘符及路径均为示例。先关闭使用这些目录的程序，确保建清单和恢复期间没人修改目录、拔盘或换盘。使用本地独立目录，预先建好清单与新目标的父目录。

## 1. 封存时建立分块清单

```powershell
$first = 'F:\KE'
$inventory = 'H:\KE-check\blocks.json'
$releasePin = Read-Host '输入可信封存记录中 release-manifest.json 的 SHA-256'
python scripts/ke_integrity.py create $first $inventory --release-sha256 $releasePin
```

核对退出码为 0，单独保管输出中的 `manifest_sha256`。**这个新值是分块清单的摘要**，与传入的主清单摘要不同。首次建基准时没有主清单外部摘要可省略 `--release-sha256`，此时须自行确认整套来源可信。

- 默认只收录 `release-manifest.json` 及其列出的受控文件，逐一核对文件大小和 SHA-256。清单外的个人文件、日志和缓存不参与恢复。生成结果只含相对路径、文件大小、整文件和每个 8 MiB 分块的 SHA-256。末块可以更短。
- 对没有发布主清单的独立资料集，可用 `python scripts/ke_integrity.py create F:\Curated H:\KE-check\curated.json --standalone`。此模式递归收录文件，跳过 `user`、`logs`、`work`、`user-data`、`log`、`.staging`、`.git`、`__pycache__`。事先人工排除其他个人内容。已存在发布主清单时禁止使用该模式。

## 2. 验盘

```powershell
$pin = Read-Host '输入另存的分块清单 SHA-256'
python scripts/ke_integrity.py verify $first $inventory --sha256 $pin
```

退出码 **0** 表示清单中所有文件通过，**1** 表示发现缺失、损坏或读错，**2** 表示命令、清单、路径或恢复过程出错。`bad_chunks` 和 `unreadable_chunks` 从 0 开始编号。多出的文件不会被验盘或恢复。验盘不运行盘内程序，也不验证资料内容是否正确。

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

工具拒绝路径穿越、符号链接、目录联接、文件硬链接和覆盖已有清单或目标。按当前 KE 约束，受控内容最多 100,000,000,000 字节，单份清单最多 64 MiB。摘要只能检测与可信基准之间的差异。请把副本放在不同物理介质上，另行备份个人数据。现有私有候选的分发限制仍然有效。

## 回归检查

```powershell
python -B -m unittest discover -s tests -p "test_ke_integrity.py" -v
```

测试仅使用临时目录和合成文件，覆盖跨块损坏、两份互补、同块都坏、读错、目录联接、硬链接和拒绝覆盖。实际分发介质及完整候选盘仍需另验。
