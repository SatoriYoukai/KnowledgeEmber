# 智识火种实践册

直接解压可信的实践册 ZIP，打开 index.html 或 KE.txt。两项练习均可离线完成，可打印。原封不动留一份空表，用个人副本填报。

- 两人交接同一批次。分开记录计划观察日、实点数量和另放的部分。算例可手算，或用 stockbook/index.html 复算。电子账不会自动保存。
- 用 25 格玩奇偶游戏。在 parity-lesson 内打开 index.html 或 KE.txt。先找一个错误，再试三个和四个。单格定位有前提，不能用这个游戏替代校验与恢复工具。
- 练习和空表为本工程编写。外部原件是可选阅读材料。这里没有农产品食用判断，也没有普通室内或低光阳台的收成保证。练习数字为虚构，外部资料只索引列明的页段。

## 只需练习时

在工程的干净副本中运行 `python -B scripts/ke_pack.py --practice --out .ke/KE-Practice.zip`。给接收者 ZIP 和通过独立可信渠道传递的整包 SHA-256。**此 ZIP 没有第三方 PDF**。无需 GitHub 权限、Python 或模型便可做纸笔练习。

## 接手的 Agent 如何加装原件

先用独立摘要核对 ZIP，再解压到新目录。以下命令在解压根目录运行，仅用 Python 3.10+ 标准库。脚本读取固定的文件清单，输出 JSON，运行前逐一确认来源、许可范围、网络预算和可用空间。读取原件要用另备的 PDF 阅读器。不要自动运行任何下载内容。

~~~text
python -I -B ke_practice.py plan
python -I -B ke_practice.py fetch --budget-bytes 34663897
python -I -B ke_practice.py verify
python -I -B ke_practice.py assemble --out KE-Practice-Private
~~~

1. 每步检查退出码，非零即停。plan 只读，remaining_bytes 为剩余响应载荷。空缓存取全 6 件需 34,663,897 字节，协议开销和重试另计。装入后还需独立副本的空间。单个文件若服务器不支持续传，可保留现场，在另一空缓存重取。不要关闭 TLS 核验或改写摘要。
2. 每条命令可附加相同的 `--id cards classic` 等选择，或只填一个编号。可选 zj、hk、sort、record、cards、classic。下载和组装相互独立。只取卡片时载荷 86,223 字节。默认缓存为解压根目录下 .ke/assets，可每次指定相同的 `--cache` 专用路径。每一缓存同时只运行一个取件任务。
3. verify 检查所选缓存。assemble 先检查缓存，在新的独立目录中逐份复制、复核，仅为选中的原件添加本地页码链接。没有装入的编号仍显示为文字。PDF 阅读器若忽略跳页，请手动按电子页序定位。下载时使用内容哈希作缓存名，成品内文档使用 pdf/编号.pdf。路径不要包含 `..`，跨目录时使用绝对路径。只传递最初的空白 ZIP。
4. 只有命令成功并给出 sha256sums 才接收。单独抄存该值，另存 SHA256SUMS。出错时保留不完整的目标，另选新目录。不要把用户台账、导出的 JSON、临时记录、缓存和原件加入下一份空白包。同盘校验只可查变化，不能证明作者身份。
5. 若某站的证书链在本机无法验证，先在可信系统中检查证书，再用原命令重新 plan。也可把通过其他可信设备获取的原件按 plan 的 cache 字段命名，放入新的独立缓存，再运行 verify。不要跳过证书或哈希校验。
6. 若源站变更导致某一项无法验证，其他项仍可分别按编号组装。勿用名字相近的文件替代。references.json 保留全份候选清单，实装子集以生成目录的 SHA256SUMS 为准。此增补独立于系统容量计划和发布清单。

## 来源与边界

复核日期为 2026 年 12 月 15 日。篇名、署名、原件 URL、选用页序、摘要和权利说明在 references.json。个人组装时保持 PDF 字节不变。不得由可下载推定整包获准发布。

- 浙江《2023 年种植业主推技术简介》只选电子 81–83 页的浙江夏季设施叶菜。未确认独立转载许可。香港黄叶白菜只索引第 4、5 页，示意时间轴与当地月份说明分开看。
- [香港渔农自然护理署操作守则](https://www.afcd.gov.hk/tc_chi/agriculture/agr_useful/agr_useful_gap/agr_useful_gap.html)选第十册的外观分组与第十一册的记录字段。适用香港农场。应查[版权告示](https://www.afcd.gov.hk/tc_chi/notices/notices.html)和各作品的例外。
- [CS Unplugged 卡片](https://www.csunplugged.org/zh-hans/resources/parity-cards/)取自坎特伯雷大学计算机科学教育研究团队，项目[许可声明](https://www.csunplugged.org/en/about/)指向 [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/)。[经典活动页](https://classic.csunplugged.org/activities/error-detection/)的繁中扫描材料页脚为 CC BY-NC-SA，版本待核。新版卡片的许可不能套用到旧版教案。
- 另有三项尚未入包。桃园盆栽蔬菜表本机未能取得可锁定的原件。UC Davis 的中文条目在抽查时指向三页销售和目录资料。iFixit 内胎图解的机翻、步骤跳转及离线 PDF 仍待复核。
