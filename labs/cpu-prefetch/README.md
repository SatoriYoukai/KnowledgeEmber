## Windows 单 CPU 专家预取实验

本目录只供离线对照。它不接入 KE 的发布、打包、默认启动或服务。需要 Windows x64、64 位 CPython 3.10 以上，以及支持 AVX2、FMA、F16C、BMI2 和 XMM/YMM 状态的 CPU 与系统。只用标准库和系统组件。以下命令从仓库根目录运行，PowerShell 示例中的输入预先放在仓库同级的 inputs 目录。

### 离线复编

先读取锁和运行轻量自测。脚本本身没有下载入口。

~~~powershell
$lab = '.\labs\cpu-prefetch'
$plan = python -I -B "$lab\build.py"
if ($LASTEXITCODE -ne 0) { throw '读取锁失败' }
$plan = $plan | ConvertFrom-Json
$plan.inputs | Format-List
python -I -B "$lab\test_lab.py"
if ($LASTEXITCODE -ne 0) { throw '自测失败' }
~~~

锁定 llama.cpp b13267，提交 fe1563f36b91a9c99b99e1a347e43edde8e5f880。核对原始 codeload 的 41,068,194 字节和 SHA-256 后，重算全部 5,154 个文件的 Git 树，要求为 b16e9c0ae30024b4d2bb6eff61870645df49ae42。工具链沿用 [KE 的 w64devkit 2.11.0 x64 输入锁](../../scripts/prepare-whisper-static.py)。原始归档可用锁中列出的官方地址单独准备。内容变化就停下复核，不自动替换摘要。

~~~powershell
$inputs = (Resolve-Path -LiteralPath '..\inputs').Path
$source = Join-Path $inputs ('llama.cpp-' + $plan.inputs[0].url.Split('/')[-1] + '.tar.gz')
$kit = Join-Path $inputs 'w64devkit-x64-2.11.0.7z.exe'
$work = Join-Path (Split-Path -Parent (Get-Location).Path) 'cpu-lab-01'
python -I -B "$lab\build.py" --build --source $source --kit-archive $kit --work $work
if ($LASTEXITCODE -ne 0) { throw '构建未通过' }
~~~

如已有完整的 w64devkit，改用 --toolchain 指向含 bin 的根目录，替换 --kit-archive 及其值。归档路径调用系统 tar.exe，仅作解包，绝不执行自解压文件。完整 9,710 条归档列表另有摘要，含上游 NSIS 的 Bin 与 bin 两个目录项。两种路径都检查展开的 9,451 项文件清单摘要。工作目录必须全新、位于仓库及成品外，工作目录和工具链使用简短、无空格的本机 ASCII 路径。保留至少 12 GiB 空闲，另留 1.2 GB 构建空间，复用工具链时另留 355 MB。失败时保留现场，勿复用失败目录作为干净输入。

构建只用低优先级单并发。编译进程组上限 1,060 MiB，系统提交余量低于 3,200 MiB 或可用物理内存低于 2,500 MiB 时中止当前进程组。短时波动后会在这次构建内从已有目标文件继续。输出在工作目录的 out 下，包含两个程序、许可和 checks.json。只运行 --self-test 及匿名合成矩阵自测。跨路径 PE 摘要可能不同，保留本次独立核验的摘要。

### 复测边界

- 两版均使用 [加载补丁](load-prefetch.diff)，保持只读 mmap 和 lazy，禁整份映射初始预取、预热和重排。只在 ggml-backend.cpp 将 GGML_SCHED_MAX_SPLIT_INPUTS 从 30 调为 4。上游可扩容的输入数组和下一 split 预取上限只在本实验的 1 个 CPU 后端、1 split、1 copy 下考察。多设备与并行副本的额外节点容量未验证。
- [实验补丁](expert.diff)仅对 expert 版 CPU MUL_MAT_ID 生效。[辅助函数](ke-expert-prefetch.h)由原线程 0 在选中计数完成后、现有同步点前调用。只把已选连续专家的完整内页提交给 PrefetchVirtualMemory。每批最多 8 MiB 和 32 段，每算子最多 64 批。非只读映射、非权重、内存紧张或 API 失败均回到原计算。API 成功量无法直接换算成物理读盘量或速度收益。
- [合成算子对照](test-operator.c)测试 1 行、64 行、可写映射和无权重标记四个用例。两组各 6,176 个输出均须逐个等于参考整数。专家版要求分别接受 32,768、16,384、0、0 字节。此项包含实际 Windows API，无法替代量化模型实测。

### 仅在明确需要时手工测一次

保留上文的 $lab 和 $work。下例只查运行保护，不打开模型。输入本次从可信构建另存的程序摘要，避免只信待验程序旁的清单。

~~~powershell
$exe = Join-Path $work 'out\ke-llama-lab-expert.exe'
$pin = Read-Host '输入此程序独立保存的 SHA-256'
python -I -B "$lab\trial.py" --test-guard --program $exe --sha256 $pin
if ($LASTEXITCODE -ne 0) { throw '运行保护未通过' }
~~~

仅当程序的唯一参数为 --test-guard 时，启动检查要求连续 5 次系统提交余量和物理可用量至少为 4,770 和 4,950 MiB。自测只验证进程组和工作集硬限制已生效，无法证明具备真实推理所需余量。

下列独立命令才会运行一轮真实的 35B 问答。要求同级 inputs 下的 models 保持 [模型锁](../../assets.json) 规定的原目录和三个分片名称。9B 单文件可选 --model 9b。对照组改用 ke-llama-lab-sched4.exe 及其独立摘要。

~~~powershell
$models = Join-Path $inputs 'models'
python -I -B "$lab\trial.py" --run --program $exe --sha256 $pin --model 35b --models $models
~~~

入口逐件核对模型长度和 SHA-256，会影响系统缓存。按 0.45 秒间隔连续 5 次确认系统提交余量和物理可用量分别达到 5,360 和 7,250 MiB 再起跑。进程组上限 1,550 MiB，子进程工作集硬上限 3,000 MiB。每 35 毫秒检查一次，若 RSS 超过 3,300 MiB、系统余量低于 3,200 或 3,400 MiB，或超过 300 秒，仅停止本次进程组。禁止放宽守卫来获取成功样本。

固定 CPU 三线程、上下文 512、batch 和 ubatch 各 64、最多生成 8 个 token。固定题为“有8张纸，送出3张，还剩几张？只回答数字。”记录首 token、EOG、退出及峰值。只有答案为 5、正常 EOG、UTF-8 完整且进程正常退出才记完成。中止的对照不能当作完整耗时。实验输出含专家编号，留在仓库外。

### 用同五道短题比较各档

保留上面的 $lab、$exe、$pin 和 $models。只可使用经验证的 expert 版本。第一条命令输出题面、判据、协议摘要和限制，不读取权重。第二条跑测试。第三条只示范明确指定一个模型后的运行。

~~~powershell
python -I -B "$lab\probes.py" --compact
python -I -B "$lab\test_probes.py"
python -I -B "$lab\probes.py" --run --compact --program $exe --sha256 $pin --model 35b --models $models
~~~

可选 1.7b、4b、9b、27b、35b。前两款为 Spark。每道题单启一个进程，只尝试一次。若连续两道未完成，后面标为未启动。若等待起跑条件达 480 秒仍未满足，停止本组。记录首词元时间和进程退出时间。只有退出正常、出现 EOG、回答去除两端空白后与预定值完全相等才计正确。错误、未完成、未启动分别列明。不要根据结果改题或重抽。

默认沿用单题试验的保护。加 --compact 将工作集硬上限收至 2,300 MiB，RSS 停止线收至 2,600 MiB。启动前可用物理内存要求为工作集硬上限加 4,250 MiB，即 6,550 MiB。提交余量的启动要求、运行中的系统停止线、进程组上限和超时均不变。五题中含上面已用过的一道题，不能当作盲测，更不能把五个短答案的正确数解释为完整任务成功率。

### 让程序读同一组证据

[open_book.py](open_book.py) 固定使用[原题组](../../evaluation/README.md)开头的 Q01 至 Q04。依次考查直接查找、综合计算、地区是否合适和材料里没有答案的情况。逐题校验输入和评分点。需要有对应机构原件的 v0.2 新版阅读目录。程序在本地重建检索页并核对字节，交给模型的只有问题和资料卡。没有原件或摘录变了时，应报告缺失或版本差异。

保留前文的 $lab、$exe、$pin 和 $models。需从支持 2,048 上下文的对应源码另行构建。下方第二个命令只核对提示和判据，不运行模型。最后一条才运行已指定的一组。

~~~powershell
$reader = Read-Host '已验的完整阅读版目录'
python -I -B "$lab\open_book.py" --root $reader
if ($LASTEXITCODE -ne 0) { throw '试题与输入不符' }
python -I -B "$lab\test_open_book.py"
if ($LASTEXITCODE -ne 0) { throw '实测入口自检失败' }
python -I -B "$lab\open_book.py" --root $reader --run --program $exe --sha256 $pin --model 35b --models $models
~~~

仍然使用三线程、贪婪解码、关闭思考、批量 64、2,300 MiB 工作集和同一停止条件。上下文和最大生成词元只能成对使用，短题为 512 与 8，证据题为 2,048 与 192。后一组只关闭逐算子的预取明细并限制库日志，保留预取计算及计时事件。每个进程最多 300 秒。连续两题未完成或启动前等满 480 秒即停止本组。每题一次，已中止的输出不送审。首词元时间包括加载与读题。各题单独启动，无法与复用对话服务的请求耗时直接比较。

第一行 JSON 留作运行条件，之后每题一行。回答、时间、格式、内容分数分开看。不要把运行原始输出上传到仓库。只给独立评审问题、资料、完整回答和两条判据，隐去机型、时间和组名。按题核对后再记录人工评分。少一道就少一个可比分母，须另报未完成数量。

### 许可与署名

保留 [MIT 许可](LICENSE)及 The ggml authors 的署名。上游内嵌 JSON 来自 Niels Lohmann，llamafile SGEMM 来自 Mozilla Foundation。原文和版权声明随锁定源码展开。工具链运行库另有各自条件。此实验不包含上游整份源码、模型或预编译程序，也不作对外分发授权判断。
