# KE 公开输入取件封套

给没有源码仓库访问权限的接收者。拿到 ZIP 和从可信渠道单独取得的 SHA-256 后，即可通过 Python 3.10+ 标准库查看计划、取件、续传和复验。运行取件程序无需 Git、项目仓库或 GitHub 令牌。上游文件是否仍公开可用需在取件时确认。

## 制作端

在受信任的源码根目录执行。选择一个尚不存在的 ZIP 文件。

```powershell
python -B scripts/ke_pack.py --out .ke/KE-Fetch.zip
```

脚本离线读取[现有计划锁](PLAN.md)，输出整包 `bytes` 和 `sha256` 的 JSON。ZIP 不提交 Git，脚本不会上传文件。将 SHA-256 保存在包外，并通过接收者信任的独立渠道核对。制作时未联网，不能据此承诺上游可达。

只导出五个固定名称的文件。中文 `AGENTS.md` 提供操作顺序，`ke_fetch.py` 提供入口，`ke_catalog.py` 复用缓存验证和串行取件逻辑，`plans.json` 保存公开直取项和九种组合，`SHA256SUMS` 记录前四项的内容摘要。文件顺序、时间戳和权限固定，使用无压缩 ZIP。同一版本可重复生成相同字节。封套不包含个人目录、仓库地址、构建步骤、第三方原件或程序二进制。

## 接收端

**先核对整包摘要，再解压和运行任何脚本。** 例如在 PowerShell 中运行下列命令，将输出与另行取得的 64 位 SHA-256 十六进制值逐字比对。来源不明、摘要不符或没有可信比对值时先停止。

```powershell
Get-FileHash -LiteralPath .\KE-Fetch.zip -Algorithm SHA256
```

解压到全新、仅自己可写的目录。在解压根目录阅读 `AGENTS.md`，只运行 `ke_fetch.py`。程序会在加载取件辅助模块前核对内部摘要。内部摘要可检出传输或存储损坏，不能代替独立取得的整包摘要。程序没有内置发布者签名。

### 先看选项

```powershell
python -I -B ke_fetch.py plan --capacity 128 --json
python -I -B ke_fetch.py plan --capacity 128 --profile legacy --module profile --json
python -I -B ke_fetch.py plan --capacity 8 --id cdc-132189 --json
```

默认组合按 8、32、64、128、256、512 GB 排列，依次为 `rescue`、`field`、`balanced`、`community`、`archive`、`archive`。128 GB 还可选 `balanced`、`legacy` 或 `archive`。

| 128 GB 组合 | 模型取舍 | 全部直取件数 | 空缓存字节 |
|---|---|---:|---:|
| balanced | 公共的小模型和 9B | 263 | 41,149,248,277 |
| legacy | 加 27B | 265 | 61,054,264,693 |
| community | 加 35B-A3B | 269 | 75,098,983,813 |
| archive | 同时保留 27B 与 35B-A3B | 271 | 95,004,000,229 |

- `--capacity` 必填。省略筛选条件会选中整档。查看所有选项可直接读包内 `AGENTS.md`。
- `--module` 按模块筛选，可同时列出多个模块，如 `--module ocr ke-web`。模型和运行器的模块名为 `profile`，与 `--profile legacy` 中的组合名用途不同。
- `--id` 按一个或多个资产编号筛选，与 `--module` 互斥。所选项须在当前组合内。筛选不会自动拉取依赖。
- `plan --json` 的 `downloads` 已按哈希去重，含 URL、字节、SHA-256 或 SHA-512、默认缓存名和 `uses`。共享同一摘要的两个 CUDA 依赖只计一次。只选其中一个编号时取该编号对应的来源。
- 计划只读。它会复算已有完整缓存文件的摘要，大文件可能需要较长时间。`download_bytes` 是总载荷，`remaining_bytes` 是匹配当前缓存和断点后本次预计新增的文件字节。完成续传后才校验整个文件。不能把已有的断点字节视为已通过校验。

### 批准预算后取件

下例仅取四份 PDF。先确认选择范围、可用空间和流量，逐条检查退出码。任一步失败即停。

```powershell
python -I -B ke_fetch.py plan --capacity 128 --module manuals --json
python -I -B ke_fetch.py fetch --capacity 128 --module manuals --budget-bytes 3239125
python -I -B ke_fetch.py verify --capacity 128 --module manuals
```

`fetch` 必须显式提供非负整数预算。它在发送请求前核对已有缓存、待取字节和可用空间。预算不足时不下载。预算只约束这次调用的新增响应载荷。协议成本、失败重试及多次调用仍应按实际流量管理。默认缓存位于解压根目录下的 `.ke/assets`，各命令均可传相同的 `--cache` 专用目录。自定义缓存时沿用 `cache` 的文件名，目录由参数决定。

来源须满足模块对应的 HTTPS 主机清单，拒绝包含凭据、查询串、路径穿越和整张底图的输入。重定向须保持 HTTPS。仅从清单读取地址，不接受外部 URL 或安装命令。下载时串行持锁写入 `.part`，续传要求正确的 HTTP 206 区间，长度与全量摘要符合后才转为 `.asset`。中断后先重新执行相同选择的 `plan`。保留损坏缓存或不一致的断点，另选全新目录复核。不要并发写入、绕过校验或更改摘要。

## 交付范围

只取普通下载项。地图模块包含工具和许可资料，未包含全球底图、地区裁切数据或 Range 账本。历史网页和许可快照、随原仓库提供的构建输入、编译环境及制盘程序均不包含在内。取件成功不能替代上游签名检查、授权复核、构建或运行验收。下载的程序、归档和模型都不会自动解包或执行。

制作端可运行 `python -B tests/test_ke_pack.py`。测试覆盖两个独立导出的字节一致性、脱离仓库运行、九种组合、选择过滤、预算不足、篡改拒绝、模拟断点续传及重新核对缓存，不从上游下载。

## 2026 年 12 月 15 日的实测记录

本次 v0.2 下载包共 176,119 字节，整包 SHA-256 为 `802314d3e9decb1ab1f0c8393e4ae1f825a992307fe86f3858091096346cb276`。内容为两份 Python 脚本、AGENTS.md、plans.json 及 SHA256SUMS。更新脚本、输入或计划后请重新生成并另存新摘要。

在独立目录测试了四份 PDF 的首次取件与全量复验，共 3,239,125 字节。另先取得 Qwen4 第一片的 262,144 字节再交给下载工具，续传 10,685,888 字节，整片 10,948,032 字节通过哈希校验。两组再次以零字节预算运行均复用已验缓存。其他直取件的远端可用性须逐项实测。
