# 不用模型的阅读版

想把原文、纸笔小册、浙江地图和图片识字一起交出去，选这个版本。打包上限 500,000,000 字节，组装时需要的空间更大。仅需小册和空白台账时，选[随身版](../README.md#立即打开)即可。

## 拿到文件夹时

1. 用手边的浏览器打开根目录的 `guide.html` 或 `find.html`。两个入口都不需要启动服务。不支持脚本时可看全目录，只有文本阅读器时用 `core/KE.txt`。机构原文要先核对地区、日期、单位和适用条件。
2. 如需地图或识字，从可信的盘外记录取得[验盘工具和摘要](INTEGRITY.md)，核对整份成品后，在 Windows x64 双击 `Read-KE.cmd`。本机地址只在窗口开启时有效。若浏览器没有自动打开，照窗口给出的完整地址访问。用完关网页，回到窗口按 Ctrl+C。
3. 地图使用固定快照。放大后查当前画面的地名，等地名加载完整再打印。现场变化需另核实。识字时从自己的目录选图片，逐个核对人名、日期和数字，另存到私人位置。浏览器可能保留缓存、历史和下载。

阅读版没有对话模型、编程工作台、语音转写或带图百科。本机服务只监听回环地址，关闭编程接口及其静态页面，不初始化个人工作区。它没有给局域网其他设备提供服务。手动启动服务时请显式使用 `--reader-only`，需要自动打开网页时用 `--open-reader`。不要在陌生浏览器里处理敏感图片。

## 给接手制作的人

在 Windows x64 上使用干净的同一版源码。工具依赖、地图分段流量和旧快照规则见[模块说明](MODULES.md)。每步检查退出码，遇错停在该步。命令默认使用仓库下的 .ke 工作目录。

```powershell
$modules = 'ke-web','ocr','maps','map-ui','glyphs','manuals'
python -B scripts/ke_catalog.py check
python -B scripts/ke_inputs.py plan --map-text @modules
python -I -B scripts/ke_map_text.py plan
```

旧版 56 件中有两份网页已不能原样重取。现在建议单独[核对四份交付正文](MAP-TEXT.md)，其余 52 个直取件空缓存合计 422,439,119 字节，已计入制作机用的 SDK。四份来源页另预留 400,000 字节响应预算。浙江区域地图的 Range 请求受累计账本约束。确认下载预算、磁盘空间和依赖后再执行。有四份已验 TXT 时按原名放入专用的 `.ke/map-text` 目录，跳过第二行的 fetch。复用下载包时，将按摘要命名的缓存放入 `.ke/assets`。保留旧版的完整四份网页和对应摘要时仍可按[原始模块方案](MODULES.md)单独复现。

```powershell
if (!(Test-Path -LiteralPath .ke)) { New-Item -ItemType Directory .ke -ErrorAction Stop }
python -I -B scripts/ke_map_text.py fetch --out .ke/map-text --budget-bytes 400000
python -I -B scripts/ke_map_text.py verify --out .ke/map-text
python -B scripts/ke_inputs.py fetch --map-text --budget-bytes 422439119 @modules
python -B scripts/ke_inputs.py verify --map-text @modules
python -B scripts/ke_inputs.py seed --map-text @modules
powershell.exe -NoProfile -File scripts/build-ke-web.ps1 -Offline
python -B scripts/prepare-ocr.py
python -B scripts/prepare-map-ui.py
node scripts/prepare-map-glyphs.mjs --resume
```

全新地图工作区只初始化一次。续制时复用原账本，跳过第一行。已有可核验的地图产物和凭据时不必重取。不要下载全球底图。

```powershell
python -B scripts/prepare-zhejiang-map.py --init-budget
python -B scripts/prepare-zhejiang-map.py --verified-source-text .ke/map-text
```

下面使用可直接取回的四份 PDF。在已有九份原文的场景，改用[已审快照迁移](CONTENT.md)，或者把 `--manuals-from` 指向经核对的成品根目录。工具重新验证整个原文子目录，只取通过白名单检查的内容。旧速查卡、档案以外的文件及个人目录不能混入。

```powershell
python -B scripts/prepare-manuals.py --pdf-only --destination .ke/reading/resources/manuals
$target = '--work','.ke','--manuals-from','.ke/reading','--out','.ke/out/KE-Reader'
$plan = python -B scripts/ke_reader.py plan @target | ConvertFrom-Json
if ($LASTEXITCODE -or -not $plan.ready -or -not $plan.expected_manifest_sha256) { throw 'Reader inputs incomplete' }
$plan | Select-Object files,estimated_total_bytes,expected_manifest_sha256
```

核实清单、容量和所有输入。另存预期摘要。仅当输出目录尚不存在时运行下一步。

```powershell
python -B scripts/ke_reader.py build @target --sha256 $plan.expected_manifest_sha256
```

计划和组装两次核验来源、组件凭据和文件，成品落盘后按同一摘要复验。发生中断时保留现场，在新的空路径重做计划。复制到目标介质前另做[分块清单](INTEGRITY.md)，复验实际副本，并按[交接演练](HANDOFF.md)在断网、只读、中文路径下检查退出清理、地图稀有字和识字误差。软件、字体、地图和原文的传播授权仍需逐件确认。

## 只有交接包时

在[统一交接包](STARTER.md)的解压根目录运行以下两条只读命令。第一条借用 32 GB 档的来源表，按六个模块筛出同一批 52 件，排除了模型、语音和百科。第二条另列四份正文。两条都不下载。实际取件时将 `take` 另复制到工作区，按其中的 `AGENTS.md` 操作。制作端仍需对应版本的源码、区域地图和构建环境。

```powershell
python -I -B take/ke_fetch.py plan --capacity 32 --module ke-web ocr maps map-ui glyphs manuals --omit-map-pages --json
python -I -B take/ke_map_text.py plan
```
