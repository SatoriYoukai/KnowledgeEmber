# 口袋资料夹

**适合先给自己留下一份能直接用的知识副本。** 下载完成后，整份解压，打开根目录的 `index.html` 或 `KE.txt`。不需要在接收设备上运行程序或安装模型。HTML 里的计算器和流水账使用浏览器脚本，纸笔练习、空表与原文目录在禁用脚本时仍可读。阅读 PDF 需本机支持。不要只在 ZIP 预览器里打开一页。

| 手边的问题 | 从哪里开始 |
|---|---|
| 约好图书馆见，具体在哪个门等 | 首页第一张卡，两人分别记下约定并复述 |
| 物资还能用多久，怎样交班 | 首页第 02、03 项。再用实践册里的流水账复算 |
| 想核对某条通知的来源 | 首页第 04 项。查阅机构资料时先辨认适用地区和日期 |
| 停电时想教孩子一节课 | 第 05 项画平面图，或两人玩翻格练习 |
| 想从观察一直记到分拣交接 | 打开实践册，按编号核对电子页，记录实际数量 |

`find.html` 只搜小册和原文入口，实践册从首页直接打开。外部来源链接用于溯源。断网时看本地原文，不必点击站外链接。写过的表格、照片和导出的台账另存，待复制的目录始终保持空白。

## 用文本阅读器找原件

如果接手人只有文本阅读器，制作方可把一张索引随资料夹另存。它会标出小册章节、实际收录的机构原文、地区和日期性质。装入实践册的版本还会列出六份 PDF 的文件名及电子页码。下面的输入目录已解压，输出文件必须在目录外，且尚不存在。

```powershell
python -B scripts/ke_text_index.py --root .ke/KE-Static --out .ke/原件定位.txt
```

把索引和相应资料夹一起交给接手人。索引为 UTF-8 纯文本，路径从资料夹根目录算起，不收录个人笔记。换版要重新生成。它复用本版小册、原文和实践件的校验，不替代全盘验收。若只有目录可读，可以先记下机构、日期和文件名，待有浏览器或 PDF 阅读器时查原件。

## 制作机取得十份直接输入

已有可信的[静态版重建包](SEED.md)和独立记录的摘要时，只需按包内步骤取件和组装，无需下载源码或准备旧盘。下面是从源码开始制作的路径。

使用同一版本的源代码，按[原文库](CONTENT.md)和[实践册](PRACTICE.md)的规则，确认用途、许可、预算后再取件。以下命令面向有 Python 3.10+ 的 PowerShell 制作端，以干净的仓库根目录为起点。每一步检查退出码，出错时停止。只有两行 `fetch` 需要访问上游。空缓存下载正文共 37,903,022 字节，不含协议开销及重试。暂存、缓存、制作和接收副本另计。

```powershell
python -B scripts/ke_catalog.py plan manuals --json
python -B scripts/ke_pack.py --practice --out .ke/Practice.zip
Expand-Archive -LiteralPath .ke/Practice.zip -DestinationPath .ke/Practice
python -I -B .ke/Practice/ke_practice.py plan
```

```powershell
python -B scripts/ke_catalog.py fetch --budget-bytes 3239125 manuals
python -B scripts/ke_catalog.py verify manuals
python -B scripts/prepare-manuals.py --pdf-only --destination .ke/reading/resources/manuals
python -I -B .ke/Practice/ke_practice.py fetch --budget-bytes 34663897
python -I -B .ke/Practice/ke_practice.py verify
```

## 离线组包

计划和实际组包都会读取并核验输入。脚本会在临时目录重建空白表格、索引和原文入口。不会调用来源盘中的代码，也不需要从来源盘拷出已用过的页面。先看计划，另存摘要，再用相同输入生成新的 ZIP。

```powershell
$inputs = '--manuals-from','.ke/reading','--practice-cache','.ke/Practice/.ke/assets'
$plan = python -B scripts/ke_static.py plan @inputs | ConvertFrom-Json
if ($LASTEXITCODE -or -not $plan.sha256) { throw 'Static ZIP inputs incomplete' }
$plan
```

```powershell
python -B scripts/ke_static.py build @inputs --out .ke/KE-Static.zip --sha256 $plan.sha256
if ($LASTEXITCODE -or (Get-FileHash .ke/KE-Static.zip).Hash -ne $plan.sha256) { throw 'Check ZIP' }
```

- 只取公开输入的实测版为四份机构原文加六份实践 PDF，ZIP 38,069,767 字节。五份历史网页未计入。没有旧盘也能制作。
- 有同版已审原文包时，可把 `--manuals-from` 改成含 `resources/manuals` 的目录。程序复验该子目录的完整内容，不允许把已撤下的速查卡混回去。
- `--prints` 为可选的打印稿目录，须在两次命令中一致。只接受脚本中锁定的九页手册和五幅浙江地图样张这一对 PDF，仓库不含这两份个人成品。没有它们时首页自动去掉相应链接，网页本身仍可打印。
- 本次九份原文、六份实践 PDF 和两份打印稿的个人候选副本有 53 个文件，解压后 43,965,697 字节，ZIP 为 43,973,805 字节。两种体积分别受 100,000,000 字节上限约束。内容版本变化后应以新计划为准。
- 交接时从独立可信渠道核对 ZIP 摘要，解压后可再查 `SHA256SUMS`。如需[分块校验与恢复](INTEGRITY.md)，在已核实的解压目录外生成 `--standalone` 清单并另存摘要。不要把同盘的一串数字当成来源证明。
- 版本状态为 `distribution_blocked`。技术上能取回和核验，不代表有权公开发布整包。不要把原件、临时缓存、个人打印稿和组好的 ZIP 提交到仓库。
