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

系统需提供 .NET Framework 4.x 的 64 位 C# 编译器。构建命令会运行模拟测试并产生 `package\Start-KE.exe`。用 `-OutputDirectory` 可改到独立的构建目录。

```powershell
.\scripts\build-launcher.ps1 -Test
```

## 本地资料服务 ke-web

在**制盘电脑**上首次构建时允许联网，准备 curl.exe。脚本下载固定的 [.NET SDK 10.0.403](https://builds.dotnet.microsoft.com/dotnet/Sdk/10.0.403/dotnet-sdk-10.0.403-win-x64.zip) 压缩包，按 SHA-512 核验，使用项目内的 NuGet 配置恢复依赖。SDK 包为 300,745,255 字节，另需运行包、解压及发布空间。可用 `-Plan` 查看具体路径和 SDK 摘要，此命令不安装、不联网，也不校验现存压缩包。

```powershell
.\scripts\build-ke-web.ps1
python -B tests/test_ke_web.py
```

发布目录默认是 `.ke\staging\publish\ke-web`。测试需要本机 Python 在 PATH 中，以便编程工作区的验证用例执行示例命令。测试使用临时样本，记录位于 `.ke\staging\ke-web-tests\http-results.json`。单独运行测试但缺少可执行文件时会报错，使用 unittest 自动发现时则跳过该组。

已保留 SDK 压缩包和 NuGet 缓存的制盘电脑可在断网下尝试下列命令。只允许缓存内的本地包源，依赖缺失时应补齐缓存再构建。

```powershell
.\scripts\build-ke-web.ps1 -Offline
```

支持自定义 `-MotherRoot`、`-ScratchRoot` 或 `-PublishDirectory`。`-MotherRoot` 下的 `staging` 保存 SDK、NuGet 包和默认发布物。`-ScratchRoot` 只改变临时文件、构建中间产物和可丢弃的缓存。建议在专用 PowerShell 会话中构建，开发环境脚本会更改本会话的临时目录等环境变量。

要验证另一份已构建的服务，可传入 `python -B tests/test_ke_web.py --exe "完整路径\ke-web.exe"`。组装时应复制**整个**发布目录到 `runtimes/windows-x64-ke-web/`，包括可执行文件、运行环境、许可声明和 `ke-publish-manifest.json`。

## 组装与校验

组装配置仅在本地生成。配置文件本身可用相对路径，内部的 `destination`、`asset_store`、`staging`、`package_source` 及组件来源必须是绝对路径。使用各自独立的专用目录。手册随 `package_source/resources/manuals` 供给，审核规则见[内容说明](CONTENT.md)。旧手册和未经审核的同路径组件会阻止组装。整盘组装保留 5 GiB 空闲余量，项目上限 460,000,000,000 字节，可通过配置进一步收紧。

这组例子使用 `rescue` 模型和本地资料服务。先构建上面的启动器与 ke-web，在没有个人资料的专用预览目录中操作。先看下载计划，再运行第二条命令获取模型和运行器。

```powershell
python -B prepare-ke.py --profile rescue --plan
python -B prepare-ke.py --profile rescue
python -B scripts/ke_release.py --profile rescue --modules web --destination .ke/release-rescue --out .ke/release.local.json
```

`ke_release.py` 使用与预览一致的档位，生成一次性的本地配置。切换档位时另选预览目录、发布目录和配置文件名。若 `ready` 为 `false`，先补齐列出的缺项再预览组装。成品目录与预览目录各存一份完整副本，需要另算缓存及临时空间。

```powershell
python -B scripts/assemble-release.py --config .ke/release.local.json --plan
python -B scripts/assemble-release.py --config .ke/release.local.json
python -B scripts/assemble-release.py --config .ke/release.local.json --verify
```

先检查 `ready`、`unresolved_components`、`estimated_total_bytes`、`additional_space_budget_bytes` 和输出目录。预览不会复制或锁定文件，但会检查手册。缺失项会显示 `ready: false`。原配置丢失时，可运行 `python -B scripts/assemble-release.py --verify --destination "成品目录的绝对路径"` 独立核对受控文件。校验依据是盘内清单。要防止清单随文件一同被替换，应另存盘外摘要，参阅[完整性与恢复](INTEGRITY.md)。

发布标签为 `v0.2-private-candidate`。组装成功后仍需真实环境验收和逐项分发许可核对。

