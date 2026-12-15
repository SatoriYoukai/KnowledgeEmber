# 浙江地图的四份来源文本

制作 2026-11-09 底图快照对应的浙江地图时，可以单独取得和核验四份公开来源文本。网页模板和隐藏字段可能变化。这里按原制作规则提取可见正文，核验文件名、标题、原网址、文件字节数、整件 SHA-256 和纯正文 SHA-256。任一项变化都停止。此流程没有核验原始 HTML 的历史摘要，也不作许可判断。

## 单独取件

从可信来源取得 `ke_map_text.py`，先比对交付包的独立摘要。在脚本所在目录运行以下命令。仓库副本位于 `scripts` 目录。只需 Python 3.10 或更高版本及标准库。联网的 `fetch` 另需系统提供支持 HTTPS 的 curl，Windows 上调用 `curl.exe`。

```text
python -I -B ke_map_text.py plan
python -I -B ke_map_text.py fetch --out map-text --budget-bytes 400000
python -I -B ke_map_text.py verify --out map-text
```

每步检查退出码和输出的一份 JSON。成功返回 0 且 `ok` 为真，失败返回非零。可选的 `--json` 不改变输出格式。

- `plan` 离线列出四个来源、固定摘要、允许的跳转和预算。此时 `verified` 为假。
- `fetch` 需要一个尚不存在的专用目录，父目录必须存在。四页合计预留 400,000 字节，每页响应正文最多 100,000 字节。给出更高预算也不提高上限。请求头、TLS 等线路开销另计，重试也会消耗流量。成功时 `response_bytes` 包含跳转中实际收到的响应正文（若有）。
- `verify` 只在本地读取。目录必须恰好含下表四份普通文件，不使用软链接、重解析点或额外的清单。核验随盘文件时，先把四份文件原样复制到同一专用目录，不要把混有地图瓦片的目录直接传入。
- `fetch` 和 `verify` 成功时 `verified` 为真，`html_snapshot_verified` 仍为假。交接时一并保留可信脚本或独立摘要，核验记录另存于四份文件所在目录之外。

| 交付文件 | 字节数 | 原始来源 |
|---|---:|---|
| LICENSE-ODbL.txt | 25,788 | [Open Data Commons Open Database License v1.0](https://opendatacommons.org/licenses/odbl/1.0/index.html) |
| SOURCE-Protomaps.txt | 1,890 | [Protomaps Basemap Downloads](https://docs.protomaps.com/basemaps/downloads) |
| SOURCE-OpenStreetMap-copyright.txt | 5,457 | [OpenStreetMap Copyright and License](https://www.openstreetmap.org/copyright) |
| LICENSE-NaturalEarth-terms.txt | 4,467 | [Natural Earth Terms of Use](https://www.naturalearthdata.com/about/terms-of-use/) |

四件合计 37,602 字节。每份按 UTF-8 无 BOM 保存，依次为原标题、原网址、空行和规范化正文，使用 LF 换行。改用其他换行符也会导致校验失败。

脚本调用 curl 时先用 `--disable` 忽略个人配置，仅用 HTTPS，沿用系统网络环境。每个固定地址一次请求，不自动重试。只有 ODbL 原地址可按固定顺序接受同站的两个 HTTP 301 跳转，先到 `/licenses/odbl/1-0`，再到 `/licenses/odbl/1-0/`。跳转页与最终页共享该件预算。其他地址或状态异常立即停止。响应经内存管道提取，四件均通过才创建目录写入 TXT，不保存网页、响应头或隐藏字段。若出现 403、406、摘要不符或写入失败，保留已有材料，另查可信的四份文本副本并执行 `verify`。不要关闭 TLS 校验、自动更新摘要或把失配的原始页面写入仓库。

## 接入制图

下列步骤在完整仓库根目录运行，示例假定核验目录位于仓库旁的 `map-text`。先按[地图模块说明](MODULES.md)确认边界、剩余累计预算及专用制作目录。只有从未初始化过的新工作区才使用原有 `--init-budget`。旧账本丢失时应恢复原件。

```text
python -I -B scripts/ke_map_text.py verify --out C:\KE\map-text
python -I -B scripts/prepare-zhejiang-map.py --verified-source-text C:\KE\map-text
```

示例假定仓库为 `C:\KE\KnowledgeEmber`。将路径替换为实际目录。第二条命令会运行完整的 Windows 地图制作流程，可能发起额外下载，单独取件或只想离线验收文本时停在第一条。

`--verified-source-text` 只切换上述四份来源文本。仍需两个原有固定输入 **go-pmtiles-1.31.2.zip** 和 **LICENSE-go-pmtiles.txt**。可以把它们预置在原制作暂存目录（默认 `.ke/staging/maps`），也可让制图脚本按既有流程取得并核验。不要放进四份 TXT 的专用目录。

新制地图时，制图脚本先离线核验并复制四份文本到暂存目录。清单中这四项会标明 `source_kind=frozen-visible-text` 和 `html_snapshot_verified=false`，并保留原始网址、整件和纯正文摘要。已发布的地图仍按原有清单复验，不会因提供新参数重写来源记录。不传参数时沿用历史 HTML 的严格字节数和 SHA-256 校验。独立取件的 400,000 字节只覆盖四个来源网页，地图裁切的累计 Range 账本及传输上限保持原样。
