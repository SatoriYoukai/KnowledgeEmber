# Kiwix Windows UCRT64 制作计划

本轮按 6.2KE咨询裁定制作 Kiwix 3.8.2 的原生 Windows x64 版本，交付标签为 `v0.1-private-candidate`，分发状态为 `distribution_blocked`。docopt、libzim、libkiwix 及 kiwix-serve 已通过实际 configure、编译和链接。递归 PE 取得 40 个运行文件，受限 PATH 的 23 项 HTTP 验收及独立真实中文 ZIM 的 12 项有界 HTTP 验收均已通过。对应源码白名单由实际链接与头文件证据决定，普通用户真断网与介质验收由主执行衔接。

## 固定版本

| 项目 | 版本 | 完整提交 |
|---|---|---|
| kiwix-tools | 3.8.2 | `f76e38bdc06b86b73ba8e84a5de234a0d6c3fa3d` |
| libkiwix | 14.2.0 | `30adab733771835f25697e4f2ea18dc2eec4e92d` |
| libzim | 9.5.0 | `0e95c45ec5ebd758784060111ea5a80a08c3f9c7` |
| kiwix-build 参考配方 | r_100 | `8062f23fb42454c9e6db319abe71d2add7263de7` |
| docopt.cpp | 0.6.3 | `42ebcec9dc2c99a1b3a4542787572045763ad196` |
| Mustache | 4.1 | `c66fdd87f01f0b2d1ba704192f27355b77746a5b` |
| MSYS2 Xapian | 1.4.29-2 | PKGBUILD `72f950d88ac5e5d29e23ded555db81e4b3077ccf` |

r_100 版本表选择 libzim 9.5.0 与 libkiwix 14.2.0。UCRT64 依赖从官方包元数据另行锁定。两个库均处理 ICU 76 及之后版本的 `icu-uc` 依赖。[固定版本表](https://raw.githubusercontent.com/kiwix/kiwix-build/8062f23fb42454c9e6db319abe71d2add7263de7/kiwixbuild/versions.py)

| 实际核验的小源码输入 | bytes | SHA-256 |
|---|---:|---|
| kiwix-tools 固定提交 tar.gz | 542325 | `4a0e715885d405a6faacf44bdf275adbad2cee61e17d811d4a03221a866667a4` |
| libkiwix 固定提交 tar.gz | 1307257 | `f281b613e869d5c9ca8fa165a456d4ad3c92bce8478505888471a3552c50bac9` |
| libzim 固定提交 tar.gz | 276486 | `068c420cedd8f94db18f0e21993bf5174c09d0fa143f0a754d9b174c2f893942` |
| docopt.cpp v0.6.3 tar.gz | 27598 | `28af5a0c482c6d508d22b14d588a3b0bd9ff97135f99c2814a5aa3cbff1d6632` |
| Meson docopt 0.6.3-3 overlay | 1393 | `1f641187f9d3f35b0a5ebd2011876ef8e9b04b69b7b163095dd7dfa16219ad01` |
| r_100 docopt 安装补丁 | 986 | `ef66a6d5b9178176e07cdfc8895881686313bad4e9bf4dd3b5771ca8c3744a78` |
| Mustache 固定提交 tar.gz | 98993 | `d6528d6a92c753dde0b1340ac46a6b451628d2558339e26610a60434cd1dadb1` |

## 原生工具前缀与预算

包元数据快照来自 `https://repo.msys2.org/mingw/ucrt64/ucrt64.db`，594990 B，SHA-256 为 `54566efef64f0ad1e7e4166daf8c9383193f3df85c44058ea9cdd50eb489baed`。固定工具为 GCC 16.2.0-6、MSYS2 Python 3.14.10、Meson 1.12.1-2、Ninja 1.13.2-1 和 pkgconf 1~3.0.10-1。包清单与大小记录在 `reports/20261110/kiwix-ucrt64-package-plan.json`。

GCC、原生 Meson/Python 及运行依赖的去重集合共 56 个当前 UCRT64 包，加历史 Xapian 共 57 包，下载 159002812 B，当前包解包量 1019283896 B，另计 Xapian。源码候选按 BASE 与版本去重，含历史 Xapian 与实际启动资源对象的生成器，共 31 份，合计 315240083 B。小源码输入约 2.6 MB。制作按额外 8 GiB 工作空间核算，最终发货量由实际 DLL 集合和源码白名单确定。

各包按 SHA-256 缓存并在项目专用前缀中解包。编译环境使用该前缀的绝对路径、专用临时目录和 pkg-config 目录。工具前缀的范围限于制作端。

## 签名与对应源码

MSYS2 keyring 固定为 tag `20260814`，提交 `5d249077a0cfeec9dbf51515e5e01da413d28859`。官方 `msys2.gpg` 为 54878 B，SHA-256 为 `1257d4ccc536c53333445a618039af4c3ea3f56b96601de9af89151ea529c19a`。该 tag 的签名已在隔离 GnuPG 环境验证，签名主密钥为 Elieux，完整指纹 `87771331B3F1FF5263856A6D974C8BE49078F532`。

数据库签名已实际通过。签名主指纹为 lazka 的 `5F944B027F7FE2091985AA2EFA11531AA0AA7F57`。该主密钥当前无到期时间，固定撤销清单中无该密钥。lazka 和 Elieux 各有三个可由当前 GnuPG 接受的官方 master 认证。逐归档验证同时检查主密钥、签名子密钥、有效期、撤销清单及签名时间，并保存原始状态输出。[官方密钥体系](https://www.msys2.org/dev/keyring/)

每份实际使用的预编译包都记录原始归档、独立签名、摘要和 `.BUILDINFO`。对应源码按相同 BASE 与版本归档，核对其中的 `PKGBUILD`、补丁及生成输入。31 份候选源码包已逐项检查，130 项配方输入中，129 项普通文件均已存在，其中 106 项固定摘要一致，23 项 SKIP 均为独立签名文件。另一项为完整的 Winpthreads bare Git 仓库，其固定提交、对象完整性及导出 tar 摘要均已实核。所有实际运行、链接与头文件所属包再次按各自 `.BUILDINFO` 核对配方，CRT 与 headers 按已批准的完整共用源码映射绑定。最终只按实际闭包供应相应源码包，源码完整性与构建完成分别记账。

最终清单将把每个 EXE/DLL 的 SHA-256 绑定到实际源码和构建记录。GCC 运行库等随盘依赖也纳入源码与许可供应。制作工具记录固定版本、包摘要和实际执行命令。

## 构建顺序

制作入口使用项目目录中的 `python scripts/prepare-kiwix-ucrt64.py --plan` 查看固定预算。主执行安排磁盘窗口后，运行 `python scripts/prepare-kiwix-ucrt64.py --phase build`。`--phase acquire` 可在下载、验签和输入归档后结束；`--phase configure` 先验证 docopt 配置，后续项目配置依赖前序库实际构建。

构建源码按原 `scripts/`、`config/`、`docs/` 及根 `prepare-ke.py` 的布局归档。固定包数据库与原签名保存在 config 中，制作时使用该快照。源码包的后续获取按已记录版本和实际签名验证。

1. 验证固定包数据库、包签名及全部下载摘要。
2. 在全新项目暂存树中组合 UCRT64 前缀，核对 GCC、Python、Meson、Ninja 和 pkgconf 的实际版本。
3. 先用 `pkgconf --modversion` 与 `--libs` 验证 Xapian 1.4.29、ICU、LZMA、Zstd、microhttpd、curl 和 pugixml。
4. 用固定 Meson overlay 与 r_100 安装补丁构建 docopt 0.6.3。Mustache 的完整源码归档，头文件供应到前缀 include。
5. 依次配置并单作业编译 `zim`、`kiwix`、`kiwix-serve`。三项目均使用 `--wrap-mode=nofallback`。libzim 开启 Xapian，关闭测试、示例与文档；libkiwix 与 tools 关闭文档。
6. 从 Meson introspect 获取实际 DLL 路径，递归核对 PE 导入并形成最小运行目录。
7. 以受限 PATH 运行实际 `--help`、`--version`、回环 HTTP 及实际中文 ZIM 检索，之后由主执行完成普通用户断网验收。

所有构建与依赖子构建均为低优先级、单作业。首个可复现配置或链接错误连同命令和日志交咨询裁定。最终运行目录目标为 `runtimes/windows-x64-kiwix`，构建记录保留源文件、`static/` 数据、i18n 输入、资源生成脚本及安装流程。

构建记录包括 GCC 默认 `__cplusplus`、各项目实际 `compile_commands.json`、配置参数与允许记录的构建环境。docopt overlay 的 MIT `LICENSE.build`、kiwix-build r_100 的 GPL 原文以及 MSYS2 配方仓库的 BSD 原文随所用构建文件归档。历史配方许可与实际 source package 的对应关系进入源码审阅。

## 当前验收状态

| 项目 | 状态 |
|---|---|
| 固定上游提交、小源码摘要与包级预算 | 已核验 |
| 官方 keyring tag、数据库签名及主认证链 | 已核验 |
| 57 个当前包及历史 Xapian 实物签名 | 已通过 |
| 31 份候选源码包及配方关联 | 声明输入完整性与实际包配方均已核验，发布范围按 PE、linkmap 和真实头文件依赖选择 |
| docopt 0.6.3 / libzim 9.5.0 原生编译、链接与安装 | 已通过，实际标准分别为 C++11 / C++17 |
| libkiwix 14.2.0 configure / 资源生成 | 已通过，58 项复制资源逐件 SHA 一致，12 项文本预处理保持上游 |
| libkiwix 14.2.0 编译、链接和安装 | 四个独立批准补丁后已通过，保留 `-Werror`，生成的 libkiwix.pc 包含 Winsock 依赖 |
| kiwix-serve 3.8.2 configure、编译和链接 | 已通过，实际标准为 C++17 |
| 递归 PE 与受限 PATH HTTP | 已通过，40 个 PE，23 请求，实际模块来自 runtime 或 Windows |
| 实际中文 ZIM 全文检索与图片 | 独立 12 项有界 HTTP 已通过，中文检索 25 命中，词条正文 1217 汉字及图片可用 |
| 内嵌字体及 vendor JS | 原件和同版资料单独归档，精确来源、拼接差异和授权状态分项记录 |
| 对外发行 | `distribution_blocked`，cellsByRow 1.1.4 的明确授权待证 |
| 普通用户真断网与分发介质 | 主执行协调 |

## 已批准的 Windows 准备与资源兼容处理

固定 libkiwix 原始 tar 中的五个 `test/data` 符号链接使用路径与目标的精确白名单，在本轮关闭测试的工作树准备阶段排除。完整原始 tar 保留。未知链接、硬链接和树外目标均被拒绝，实际排除记录进入源码准备收据。

普通用户下，libkiwix 上游资源生成脚本创建符号链接的 Windows 分支触发权限错误。6.2 已批准独立补丁 `patches/libkiwix-14.2.0-windows-resource-copy.patch`，SHA-256 为 `ebf282ee3ebd58a80a56e41264bd2519229393973a3ad64e433c233b124716d0`。补丁仅在未发生文本预处理的分支中，对 Windows 使用 `shutil.copyfile`。Unix 符号链接、文本替换和 cacheid 算法保持上游逻辑。

重新生成资源后，58 项复制产物与原文件逐件 SHA-256 一致。原始提交、原 tar 摘要、补丁摘要、应用前后脚本摘要和实际生成命令均记录到制作收据。HTTP 验收查询默认图标、CSS、JS 及首页实际 cacheid 链接，分别核对预处理字节的 cacheid 与嵌入字节的 SHA-256。

GCC 16 在 `src/tools/pathTools.cpp` 对仅初始化、自增的局部计数器产生 `unused-but-set-variable` 诊断。6.2 批准仅删除 `size_t index = 0` 与 `index++` 两行。独立补丁 `patches/libkiwix-14.2.0-unused-path-counter.patch` 的 SHA-256 为 `da4b43307c83d25d709c883e92a998578f40caf24b9de935c7338e246f25355e`。该补丁按资源补丁之后的顺序应用，原源码 SHA-256 为 `e37bb33214ce6a5ace93e4e751eb2649ec02c3d3cb70ae174dfe883e1cfd1fba`，实际编译已通过。

各生产 DLL/EXE 输出 GNU ld linkmap，实际加载的启动对象与 archives 逐项映射回已锁包。Ninja 的真实 `-MD` 依赖记录用于核对生产头文件的包归属。两类证据与递归 PE 导入共同决定对应源码范围。6.2 已批准 CRT 和 headers 独立精确配方复用 Winpthreads 源码包中同一份完整 MinGW-w64 Git 提交，固定提交为 `e3d18511f9759d455cae20c34703eea4a0723cf3`，固定 Git archive SHA-256 为 `f96372df71b5f32f54e0c3d37e59dfc4628b41137f64a87e7ca67eda6d197185`。

第三个补丁 `patches/libkiwix-14.2.0-unused-network-counter.patch` 的 SHA-256 为 `6ab1df73d141bd6225945640c9ab77f859e2d66e554e802281b4f5627b50ca9c`。它仅删除 Windows 网络枚举中的无用 `i` 声明，并从 `for` 头移除其初始化与自增。地址处理及链表推进保持原样。第四个补丁 `patches/libkiwix-14.2.0-windows-winsock-link.patch` 的 SHA-256 为 `411012b7056fd84be333b49116ce403de944f994ad8329cc53647adac9eb3b63`。它在原 host Windows 分支的库列表中加入 `-lws2_32`，使库链接与 pkg-config 同时声明该依赖。全部原七项 Winsock 未定义引用已在真实链接中消失。

链接映射参数以 Meson 数组显式保留原 `-march=x86-64`、`-mtune=generic` 和私有 include 路径，然后仅追加一个 `-Wl,-Map`。最早的 map-only 中间配置及其日志保留，三个库均已按纠正后的实际参数重新链接。普通发布来源索引用随包相对路径连接每个 EXE/DLL、实际项目或包、完整源码、独立补丁与构建记录。

实际 linkmap 还选中 `windows-default-manifest` 的启动资源对象。已补齐相同版本 20260815-1 的官方 1973 B 源码包及其签名，源包 SHA-256 为 `bed6d206e13c6ef0149f59fb7ed0a20c8665b8f39297247aded467860830f954`。其 `PKGBUILD` 与实际二进制 `.BUILDINFO` 摘要一致，唯一 `genrc.py` 输入包含完整 XML 模板及生成逻辑。该追加输入在原生链接完成后补录，当前 attempt 的原始输入计划和各实际制作快照保留，最终固定输入计划用于新的独立重放目录。

资源验收显式发送 `Accept-Encoding: identity` 并清空全部资源覆盖变量。cacheid 使用预处理原字节的 SHA-1 前八位，HTTP 文本响应按上游嵌入步骤仅作 CRLF 到 LF 的归一后核对 SHA-256，PNG、ICO 和 TTF 保持原字节。16 个首页 cacheid 链接均通过 200 与内容校验，`/%` 与 `/%GG` 均返回 400。

独立真实 ZIM 报告随包位于 `build-records/acceptance/kiwix-3.8.2-zim.json`。报告绑定的 EXE 为 102680 B，SHA-256 为 `cfc2556a00f938fbb64471cbf1e0d35b204888950ed324ca31b07cd26c75c546`，与发布清单逐字节绑定一致。实际中文查询“计算机”得到 25 个结果，正文读取 35208 B，图片读取 1054 B，全部请求有明确上限；自有服务仅监听回环且已清理。该轮复用已验证 ZIM 摘要，未重读其完整 26.6 GB 内容。

## 成品布局与独立重放

成品根目录中的本模块清单名为 `kiwix-manifest.json`。其中 `files`、`published_sources`、`binary_bindings` 与 evidence 路径均以成品根目录为基准，实际运行目录为 `runtimes/windows-x64-kiwix`。归档源码、配方、许可和构建记录分别位于根下的 `sources`、`build-scripts`、`licenses` 与 `build-records`。

独立制作入口为 `build-scripts/scripts/prepare-kiwix-ucrt64.py`，同目录树中保留所需的 `prepare-ke.py`、固定 config 和补丁。`python build-scripts/scripts/prepare-kiwix-ucrt64.py --plan` 可在离线状态查看固定输入与预算。执行制作需另行备齐已锁定工具与依赖缓存，并指定全新的专用 E 盘 staging 目录。制作入口在该独立输出目录生成 `manifest.json`，成品组装把其原字节清单命名为 `kiwix-manifest.json`。

实际选择的 33 个包对应 28 份源码归档，CRT 与 headers 使用各自精确配方和共用完整 Git 源码。另从 GMP、GnuTLS、ICU、libidn2、Nettle、p11-kit 的已验证源码中提取 32 份原许可与署名文件，出处及逐件摘要位于 `build-records/licenses/native-original-notices.json`。完整上游源码归档与其原通知同时供应。

## 内嵌资源的资格状态

原生包的声明输入、配方绑定及许可原件库存已经核验。内嵌资源的补充原件、具体路径和资格状态由 `kiwix-manifest.json` 中的 `embedded_static_resources` 单列。

实际 `isotope.pkgd.min.js` 前 35445 B 与官方 Isotope 3.0.6 minified 文件一致，后 1831 B 为 cellsByRow 1.1.4，保留独立源文件及拼接排版差异。Isotope 主库的固定源码、实际打包依赖和许可随包供应。cellsByRow 的固定 Git tag、npm 1.1.4 包及当前官方说明均未提供可明确绑定的授权条款，其对外发行资格保持待证。

Mustache JS 4.2.0 的 23522 B ESM 源文件与固定官方提交逐字节一致，同版 MIT 原文和版权声明随包供应。7199 B 嵌入版本的压缩器及参数尚未确认。三份字体保留实际 TTF 摘要与 name table 原署名，并补齐同版许可候选的原文；候选 TTF 与实际 TTF 的字节差异及精确构建来源仍单列。

6.2 允许本机私有工程候选继续完成组装、全量校验和运行验收。对外分发门禁同时覆盖向第三方私发和共享链接，正式发行审查需解决上述授权和适用资格。
