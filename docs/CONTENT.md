# KE 应急原文库

本模块供离线查阅机构原件。新版移除了未经独立复核的六章自编手册及其搜索缓存。**旧版速查卡已停用，请勿继续照用，尤其是一氧化碳相关条目。** 相关风险说明可查[北京市政府健康提示](https://www.beijing.gov.cn/gate/big5/www.beijing.gov.cn/fuwu/bmfw/sy/jrts/202611/t20261110_4939983.html)和[英国 NHS](https://www.nhs.uk/conditions/carbon-monoxide-poisoning/)。

| 版本 | 可读原件 | 所需输入 |
| --- | --- | --- |
| `pdf-only` | CDC 的四份中文 PDF | 四份已锁定 PDF，可由脚本自动下载 |
| `archived-originals` | 上述四份 PDF、国务院办公厅预案、突发事件应对法、新西兰民防两篇简中资料、台湾环境部饮水原文 | 四份 PDF 及十六份与锁定摘要匹配的原始快照 |

两版都保留来源、日期、适用范围和单位说明。台湾台北的两份急救资料只在机器清单保留待审元数据，未提供本地正文或搜索入口。资料的 `available` 表示本地原件存在且经过完整性校验，公开发行审核仍待完成。

## 旧目录能否沿用

**不要在已使用的目录上覆盖安装。** 单独建新目录，只从旧资料中取回锁定原件和证据。转交空白盘前，在[新版验盘器](INTEGRITY.md)选第 4 项。这个检查会拒绝多余项目和两个已停用的手册目录。手动打开旧盘、个人浏览器缓存或历史会话仍可能看到旧内容。

2026 年 12 月 15 日进行了一轮独立撤下核查。旧版六份自编 HTML 的 37 个小节均缺少逐项可定位的来源和复核签注。按章节提取旧正文独有的连续 16 字符片段，共 8,991 个。与 401 份小型文本、页面、索引和代码比对，未见有效命中。另核对了封存清单、检索卡和打印稿。这个方法能发现原文残留，无法排除改写、图片内文字或私人记录。六章仍处于撤下状态，没有根据这些检查把任何建议恢复到速查。

随后复查 9 个交接 ZIP、独立扫码页、补充阅读和当时的打印稿。ZIP 共 229 个成员。按文件摘要去重后，17 份 PDF 的 608 页中有 587 页可提取文字。以上可读文字未命中同一批片段。余下 21 页来自三份机构或教学原件，包含扫描图、封面和空白页。另看过渲染结果，仍不能将图像计入文字比对覆盖。部分原件在解析时有字体或渐变提示，试过的阅读器能显示所查练习图。保留原件和来源摘要，未重新排版原件。

分别在 [6945fac](https://github.com/SatoriYoukai/KnowledgeEmber/tree/6945face6c65e91d9f97268e912a16756581a401) 及 [82b33a8](https://github.com/SatoriYoukai/KnowledgeEmber/tree/82b33a832460c5d823436f59ff85ee074a66c577) 两个源码快照中检查了 185 份和 294 份 UTF-8 文件，同样未命中。每份快照另有三件二进制输入，未纳入这项文字检查。

## 无本地旧版时

使用 Python 3.9 或更新版本。首次下载时需有 curl。命令从仓库根目录运行，目标文件夹必须尚不存在。

```powershell
python -B scripts/prepare-manuals.py --plan --pdf-only
python -B scripts/prepare-manuals.py --pdf-only --destination .ke/work/manuals-pdf
python -B scripts/prepare-manuals.py --verify --destination .ke/work/manuals-pdf
```

`--plan` 输出 JSON。下载项含来源、固定字节数及 SHA-256。缓存位于 `.ke/assets/<sha256>.asset`，中断文件位于 `.ke/staging/manuals`。命中全部有效缓存时无需联网。单独下载四份 PDF 约 3.24 MB，精简版不含许可网页快照。目标改为 `package/resources/manuals` 即可供本地整包装配，已有目录不会被覆盖。

## 有旧版资料时

将下例中的源目录改为旧盘上含 `originals` 和 `evidence` 的目录。用新目录完成迁移，旧盘保持只读。下例不访问网络。

```powershell
python -B scripts/prepare-manuals.py --plan
python -B scripts/prepare-manuals.py --source "X:/KE/resources/manuals" --destination .ke/work/manuals-full
python -B scripts/prepare-manuals.py --verify --destination .ke/work/manuals-full
```

完整版本需要 `--plan` 的 `snapshot_required` 清单中全部十六份快照。其中有从浏览器提取的正文片段和许可声明，同一网址返回的新网页不能替代对应摘要。缺少记录时完整版本会停止。此时可明确选择 `--pdf-only`，也可同时传入 `--source` 以离线复用旧盘的四份原件。

生成器仅从固定相对路径读入通过摘要验证的文件。即使旧目录里还有自编章节、试制页、过期 HTML、索引或旧版清单，这些文件也不会被复制。脚本先在临时目录重建完整目录和检索脚本，验证通过后才公布新目录。打开新目录的 `index.html` 即可查阅，未启用脚本时可直接浏览全部本地原文。

## 组装前验证

`scripts/prepare-manuals.py` 提供只读函数 `verify_existing(pathlib.Path)`。函数按脚本内的固定摘要验证原始输入，在内存中重建预期目录和文件内容，并检查本地链接。成功返回清单字典，失败抛出 `ValueError`。存在额外文件、旧章节目录、链接或目录联接、改过的索引、缺件时停止组装。脚本和摘要应来自可信仓库。

```powershell
python -B -m unittest discover -s tests -p "test_prepare_manuals.py" -v
```

单元测试只使用临时目录和合成样本。新资料入库前，另用真实文件执行生成和离线验证。

## 资料复核

1. 为每一件材料记录发布机构、原始网址、页面或章节、发布日期与获取日期、适用人群和地区、计量单位、原始文件摘要。区分官方正文与编辑说明。
2. 核实正文、译文、图片和附件的使用条件，保留必要的许可快照和署名。证据缺失的条目暂不进入公开分发包。
3. 医疗、饮水和安全类编辑内容须逐条对照有效来源，交由独立且具备相应专业能力的复核者审查，记录复核日期、范围、来源版本和结论。未经复核的摘要不进入速查、打印稿或 AI 检索。
4. 原文变更、适用条件变化或发现错误时，同步停用相关条目和派生页面，重新审核、重建并检验整包。旧盘的纸质副本和个人缓存需要单独标明已停用。
