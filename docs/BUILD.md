# 从干净的源码副本构建 Windows x64 组件

下列命令以仓库根目录为当前目录，在普通用户的 PowerShell 窗口中运行。准备 Python 3.10 以上版本。前端脚本测试还需要支持 Node 内置测试框架的版本，如 Node 22。默认缓存和构建产物放在本仓库的 `.ke/`。克隆时无需预置成品目录、开发机盘符、手册原件或验收报告。

## 先做无下载检查

```powershell
python -B tests/test_assemble_release.py
python -B tests/test_prepare_wiki.py
python -B tests/test_prepare_zhejiang_map.py
node tests/test_home_map_ui.mjs
node --test tests/test_ocr_history_state.cjs
.\scripts\build-ke-web.ps1 -Plan
```

地图回归对本地模拟服务发出请求。未安装 OpenSSL 时 TLS 样例跳过。主页脚本故意测试资源缺失，输出会出现 `fixture missing`，以最后的断言统计和退出码为准。测试只验证脚本和临时样本。实际介质、跨盘写入、真实断网和首次使用者仍需分别验收。跨卷制盘测试可用环境变量 `KE_TEST_SECOND_VOLUME` 指向另一个卷上已有、可写的专用临时目录。

## Windows 启动器

系统需提供 .NET Framework 4.x 的 64 位 C# 编译器。`-Test` 会运行启动器、工具服务和转写保存恢复三套测试，全部通过后产生 `package\Start-KE.exe`。用 `-OutputDirectory` 可改到独立的测试目录。正式制盘用默认目录。编译产生的时间戳可能变化，准备预览后请保留这次编译的文件，直至整盘校验完成。

```powershell
.\scripts\build-launcher.ps1 -Test
```

## 本地资料服务 ke-web

服务只引用 .NET 与 ASP.NET Core 两个运行时。项目设置 `DisableTransitiveFrameworkReferenceDownloads=true`，避免 SDK 在全新缓存中另外索取 WindowsDesktop。若离线还原报告缺少 `Microsoft.WindowsDesktop.App.Runtime.win-x64`，先检查项目文件与构建脚本是否来自同一版。无需在清单之外补装桌面运行包。

在**制盘电脑**上首次构建时允许联网，准备 curl.exe。脚本按[模块清单](../catalog/modules.json)核对 [.NET SDK 10.0.403](https://builds.dotnet.microsoft.com/dotnet/Sdk/10.0.403/dotnet-sdk-10.0.403-win-x64.zip) 与两份 NuGet 运行包的来源和版本。SDK 压缩包为 300,745,255 字节，采用 SHA-512 校验。两份 win-x64 运行包均为 10.0.14，合计 52,763,920 字节，逐件核对 SHA-256。空缓存时这三项共需下载 353,509,175 字节，另需解压、编译和发布空间。可用 `-Plan` 查看路径及摘要，此命令不安装、不联网，也不校验现存压缩包。

```powershell
.\scripts\build-ke-web.ps1
python -B tests/test_ke_web.py
```

发布目录默认是 `.ke\staging\publish\ke-web`。测试需要本机 Python 在 PATH 中，以便编程工作区的验证用例执行示例命令。若只允许服务监听 `127.0.0.1`，请设置 `$env:KE_WEB_PRIMARY_LOOPBACK_ONLY = "1"` 和 `$env:KE_WEB_ALLOW_WILDCARD_BIND = "0"`。测试使用临时样本，记录位于 `.ke\staging\ke-web-tests\http-results.json`。单独运行测试但缺少可执行文件时会报错，使用 unittest 自动发现时则跳过该组。

`-Plan` 和成品 `ke-publish-manifest.json` 中的 `source_files` 以仓库根为起点，记录每项构建输入的相对路径、字节数和 SHA-256。范围包括 `src/KeWeb/` 下的 C# 源码（跳过 `bin`、`obj` 与点开头的目录）、`KeWeb.csproj`、`global.json` 和 `scripts/` 里的 `build-ke-web.ps1` 与 `dev-env.ps1`。另含 `config/tier-a-rules.json` 和 `KeWeb.csproj` 的六份 `ReviewedText` 正文。发布时将规则原文与正文指纹表分别嵌入 `ke-web.dll` 的 `KE.ReviewedRules`、`KE.ReviewedCorpus`。构建前后会比对该清单。编译器使用独立目录中的清单副本和临时生成的空包源配置，只从两份验过摘要的本地运行包还原。项目目录的本机包源配置不参与清单、复制或还原。内容或行尾发生改变时要重新构建。组装按当前源码副本重新计算摘要，缺失来源清单的旧产物需要重新生成。SDK 压缩包单独按 SHA-512 检查，发布目录其余文件按 `files` 校验。

已保留 SDK 压缩包和 NuGet 缓存的制盘电脑可在断网下使用以下命令。先用 `-VerifyInputs` 核对三份归档的大小和摘要，此步骤不解压、不联网、不调用 .NET。两份 NuGet 包可预置在 `.ke/staging/nuget/packages/` 根目录，文件名见 `-Plan` 的 `runtime_packages`。已还原到包名和版本子目录中的同名归档也会校验。两种构建模式均从本地包源恢复，缺少固定包时仅联网模式会从锁定 URL 下载。发布前再次核对运行包缓存。

```powershell
.\scripts\build-ke-web.ps1 -VerifyInputs
.\scripts\build-ke-web.ps1 -Offline
```

支持自定义 `-MotherRoot`、`-ScratchRoot` 或 `-PublishDirectory`。`-MotherRoot` 下的 `staging` 保存 SDK、NuGet 包和默认发布物。`-ScratchRoot` 指定临时文件、构建中间产物和可写缓存的位置。配合 `-Offline` 借用只读母本时，母本须已有解开的 SDK，另指明本地 `-PublishDirectory`。建议在专用 PowerShell 会话中构建，开发环境脚本会更改本会话的临时目录等环境变量。

要验证另一份已构建的服务，可传入 `python -B tests/test_ke_web.py --exe "完整路径\ke-web.exe"`。组装时应复制**整个**发布目录到 `runtimes/windows-x64-ke-web/`，包括可执行文件、运行环境、许可声明和 `ke-publish-manifest.json`。

## 组装与校验

组装配置仅在本地生成。配置文件本身可用相对路径，内部的 `destination`、`asset_store`、`staging`、`package_source` 及组件来源必须是绝对路径。使用各自独立的专用目录。手册随 `package_source/resources/manuals` 供给，审核规则见[内容说明](CONTENT.md)。旧手册和未经审核的同路径组件会阻止组装。整盘组装保留 5 GiB 空闲余量，项目上限 460,000,000,000 字节，可通过配置进一步收紧。

[随盘文件名单](../config/package-files.json)列出源码中允许复制的页面、脚本和许可。加入文件时同时更新名单。预览另包括本机生成的启动器、经过校验的原文、检索页、所选模型与运行器及其收据。生成配方时会从制作端重新锁定启动器和名单内文件。文件夹中自行放入的笔记不会自动随盘复制。组装器在写入前验证输入和目标。专用目标中预先复制的大文件只有逐字节摘要相同时才会复用，无对应管理记录的其他版本会保留并报错。

这组例子使用 `rescue` 模型和本地资料服务。先构建上面的启动器与 ke-web，在没有个人资料的专用预览目录中操作。先看下载计划，再运行第二条命令获取模型和运行器。

```powershell
python -B prepare-ke.py --profile rescue --plan
python -B prepare-ke.py --profile rescue
python -B scripts/ke_release.py --profile rescue --modules web --destination .ke/release-rescue --out .ke/release.local.json
```

`ke_release.py` 使用与预览一致的档位，生成一次性的本地配置。切换档位时另选预览目录、发布目录和配置文件名。若 `ready` 为 `false`，先补齐列出的缺项再预览组装。成品目录与预览目录各存一份完整副本，需要另算缓存及临时空间。

```powershell
python -B scripts/assemble-release.py --config .ke/release.local.json --plan
$releasePin = Read-Host '输入预检时另存的主清单 SHA-256'
python -B scripts/assemble-release.py --config .ke/release.local.json --expect-manifest $releasePin
python -B scripts/assemble-release.py --config .ke/release.local.json --verify --manifest-sha256 $releasePin
```

先检查 `ready`、`unresolved_components`、`estimated_total_bytes`、`additional_space_budget_bytes` 和输出目录。预览不会复制或锁定文件，但会检查手册。缺失项会显示 `ready: false`。原配置丢失时，可运行 `python -B scripts/assemble-release.py --verify --destination "成品目录的绝对路径"` 独立核对受控文件。校验依据是盘内清单。要防止清单随文件一同被替换，应另存盘外摘要，参阅[完整性与恢复](INTEGRITY.md)。

## 让验收依据独立于成品

若配方中每个文件的字节和摘要都已固定且没有未决项，`--plan` 还会给出 `expected_manifest_sha256`。请核对配方、构建来源和预览目录后，把该值保存在盘外。它仅由预期清单计算，`sha256_checked` 仍为 `false`。如果值为空，说明无法提前推算，应先查缺项或对尚未固定的输入独立验收。

组装时将这个值传给 `--expect-manifest`。程序会在加锁前和加锁后两次比较预期摘要。只要配方变化影响清单、摘要缺失或格式错误，就会在写出载荷前停止。开始写入之前还要逐件读取来源核验。成功时 `approved_manifest_checked` 为 true。这一项只绑定清单里的受控文件，目标路径、额外文件与实际可用空间仍须另外检查。

组装完成时的 `manifest_sha256` 应与先前的盘外值一致。验盘时将盘外值传给 `--manifest-sha256`。工具先验证主清单，再按清单读取受控文件。成功的报告会显示 `ok: true` 和 `pin_checked: true`。从同一份待验目录现场计算摘要，无法证明这份目录与交付时相同。

```powershell
$releasePin = Read-Host '输入制盘时独立保存的主清单 SHA-256'
python -B scripts/assemble-release.py --verify --destination "F:\KE" --manifest-sha256 $releasePin
```

发布标签为 `v0.2-private-candidate`。组装成功后仍需真实环境验收和逐项分发许可核对。

