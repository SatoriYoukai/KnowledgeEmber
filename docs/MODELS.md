# KE 的 Qwen4-35B-A3B 候选资产

**35B 适合随盘保留，实际使用先确认设备条件。** 在[带原文的四题试验](../evaluation/cpu-book-20261215.json)中，三片权重通过完整校验。共用机器没有在八分钟内满足启动预留条件，35B 和较早的 27B 均未启动。这两行没有内容分数。日常先用小册和查找，硬件允许再试星火 4B。见[三种试验和标准服务对照](VALIDATION.md)。

2026-12-15（北京时间）核查。本目录保存来源、候选清单和许可证。[设备实测](VALIDATION.md)另列实物哈希、四个小模型的盲评和单独的 CPU 对照。标准程序未在这台机器的内存保护条件下完成 35B 首答。用[独立试验程序](../labs/cpu-prefetch/README.md)和三片原权重答对了一道短题。该程序没有装入成品，无法据此判断长问答、视觉效果或设备最低要求。

先看[五档短答记录](../evaluation/cpu-probes-20261215.json)。同一实验程序在这台同时运行其他任务的机器上，三款较小模型各答完五题。35B 正常完成一题，旧 27B 没有完整答复。两款均连续触发两次内存保护，后续题目未启动。不能推断更大内存、显卡加速、其他量化或长文本条件下的排名。

## 选择

| 量化 | 三片正文与同版视觉合计 | 用途 |
|---|---:|---|
| Q4_K_M | 33,512,032,704 字节 | 首选。ggml-org 直接提供，能锁定原版提交，避免引入额外推理插件。|
| Q2_K | 28,478,868,128 字节 | 节省 5,033,164,576 字节，需用相同中文问题和图像复测质量。|
| Q8_0 | 49,618,160,064 字节 | 用于有充足存储与运算资源的质量对照。|

采用 [Qwen 官方开放权重](https://huggingface.co/Qwen/Qwen4-35B-A3B/tree/c93e56b88723044caa5fb44d752795e41f7a0cc8) 的 [ggml-org 转换](https://huggingface.co/ggml-org/Qwen4-35B-A3B-GGUF/tree/3491e7cd686ae33d406931faf76db98fc6cb9c06)。后者的 [.src_sha](https://huggingface.co/ggml-org/Qwen4-35B-A3B-GGUF/raw/3491e7cd686ae33d406931faf76db98fc6cb9c06/.src_sha) 与原模型提交一致。清单采用这个固定提交的大小。上线初期发布文章中的量化和容量可能不同。本次 Q4_K 和 Q4_K_M 三片哈希逐一相同，保留后一组即可。

主清单为 [assets.json](../assets.json)，遵循资产清单 schema 1。七项均为 optional，作为整组显式选择。备选清单位于 [alternatives](../config/alternatives)，每个独立成组。若使用备选，启动器的入口文件名也需同步。主件及视觉数据合计 33,512,032,704 字节，加上 CPU、CUDA 及依赖 ZIP 得 34,341,179,163 字节。解压三份 ZIP 后合计 35,106,849,274 字节，不含外置许可证、清单、文件系统占用和制盘暂存。备选之间不累加。

## 加载和验收

本轮修订的 Windows 启动器在编译时内嵌 `assets.json`。开始 35B 推理前复核三个分片的预期字节数，选看图时另查投影文件。调换不同大小的分片、拷贝中断或误用不同量化的文件都会被拦下。相同大小的内容损坏仍须用[整盘验盘](INTEGRITY.md)发现。

手选 35B 时，新版关闭空跑预热与权重重排，启用映射和按需读取。纯文字显式关闭自动加载视觉组件。选择 CUDA 时，让 b13267 根据可用显存分配模型层，保留单会话和 CPU 投影。这样可能把一部分加载时间移到首答，无法保证低内存机器也能完成生成。正式使用前，应在目标机器记录完整首答和内存峰值。旧版已封存的启动器不随源码更新。

- 安装到 `models/qwen4-35b-a3b/`，三片同目录保留原名。正文入口为 `Qwen4-35B-A3B-Q4_K_M-00001-of-00003.gguf`。第 1 片只有 10,948,032 字节，缺少任何一片都不能视为可运行。
- 看图另选同一版本 `mmproj-Qwen4-35B-A3B-Q8_0.gguf`。MTP 加速件不在清单中。依照 [GGUF 说明](https://huggingface.co/ggml-org/Qwen4-35B-A3B-GGUF/blob/3491e7cd686ae33d406931faf76db98fc6cb9c06/README.md)，默认按需从盘读取 PLE 表。移动盘随机读和低内存环境要分别测，不能从激活参数量推断内存门槛。
- [llama.cpp 的对应改动](https://github.com/ggml-org/llama.cpp/pull/33626) 涉及分词、模板和模型。候选 [b13267](https://github.com/ggml-org/llama.cpp/releases/tag/b13267) 含 qwen4 分词分支。旧版 b12211 虽有 qwen4exp 架构名，但缺少该分词分支。新 CPU 与 CUDA 运行器分目录保留各自的依赖和许可证，使用本地文件路径及 `--offline`，不让运行器联网拉模型。
- CUDA 12.4 运行器目录另解压 cudart 包。核实包含 `cudart64_12.dll`、`cublas64_12.dll`、`cublasLt64_12.dll`。需在目标机器实测驱动、DLL 加载和 CPU 回退。
- 首次实测应覆盖硬断网开机、完整中文首答和固定样图、移盘符、缺片与错片、纯 CPU、低显存、关闭后进程退出。若用户用的是基础硬件，仍应有独立的小模型和静态资料。
- 模型 [Apache 2.0](https://huggingface.co/Qwen/Qwen4-35B-A3B/blob/c93e56b88723044caa5fb44d752795e41f7a0cc8/LICENSE)、llama.cpp [MIT](https://github.com/ggml-org/llama.cpp/blob/fe1563f36b91a9c99b99e1a347e43edde8e5f880/LICENSE)、随附 LLVM OpenMP 声明和 [CUDA 12.4 条款](https://docs.nvidia.com/cuda/archive/12.4.0/eula/index.html) 分开保留。外部分发前另核其他依赖、声明及条件。

[来源核验记录](../config/qwen4-source-checks.json) 记录 HF 固定提交 API 和 LFS 指针、GitHub 发布页哈希、HEAD 长度和 ZIP 中央目录。本次还以不跟随重定向的 HEAD 独立核对主选 4 个下载入口的提交、字节和哈希字段。以上均为上游元数据。接收后仍须逐件读取完整文件，核对实际字节与完整 SHA-256。[许可证记录](../licenses/qwen4-license-checks.json) 另列所附文件哈希和离线编排说明。


## 其他模型的单独评测

[六套小模型候选](../config/evaluation/README.md)仅用于比较。小模型清单只包含模型或投影，另需适配推理程序。以下第一条只计算预算。第二条会单独获取 4B 评测组，不覆盖默认模型。

```powershell
python -B prepare-ke.py --evaluate eval-qwen35-4b --plan
python -B prepare-ke.py --evaluate eval-qwen35-4b --budget-bytes 3398986144
```

此处的预算控制按摘要去重的选定资产总量，包含缓存文件。传输协议、重试及缓存副本另计。默认写到 .ke/evaluation/ 对应的独立目录。首次加载请先核对许可，关闭推理程序的远程拉取，并用固定样题记录文字和图像表现。

## 同题比较

使用同一份原文包和[20 道中文题](../evaluation/README.md)，先记录固定关键词的检索覆盖。再为每个模型启动独立的本地服务，在相同问题和证据下检查引用、算例、地域差异与缺资料时的回答。每份报告分别列出缺件、运行失败、可见答复和引用核对结果。保留问答原文供人工复核，避免以引用格式或下载量作为正确率。读图另用 [中文通知](../tests/fixtures/vision-notice.png) 及其[核对表](../tests/fixtures/vision-notice.expected.json)。
