# KE 轻量模型评测候选

核查于北京时间 2026-12-15。**先评测 Qwen3.5-4B 加视觉和 MiniCPM-V 4.7 1B 加视觉，保留现有默认模型。** 二者分别检验中配电脑和低配电脑能否在容量基本不变时获得看图能力。同场保留原版 Spark 作为纯文字对照。9B 档已有中文和单图工作记录，当前没有足够依据替换。

## 容量与可检验的收益

以下按十进制 GB 计算，只含每组主模型及其选定的视觉文件。每行首列链接指向独立的标准资产清单，其中的文件全部选为评测专用，使用单独目录。评测时一次只选一组及其对照，不需要把全表一起装盘。

| 对照档位和评测清单 | 合计字节 | 比原档增减 | 建议验证的收益与局限 |
|---|---:|---:|---|
| 4B · [Qwen3.5-4B](assets-eval-qwen35-4b.json) | 3,398,986,144 | −144,455,168 | Q4_K_M 与同版 Q8_0 视觉。测试是否能直接识别中文截图、复述手册警示，以及纯文字答题是否退步。|
| 1.7B · [MiniCPM-V 4.7 1B](assets-eval-minicpm-v47-1b.json) | 1,782,121,664 | +13,401,152 | Q4_K_M 配标准 F16 视觉。根目录权重模板固定关闭思考，默认 16 倍视觉压缩。观察小字、图表读数和纯文字能力。|
| 1.7B · [MiniCPM5-2B](assets-eval-minicpm5-2b.json) | 1,561,318,368 | −207,402,144 | 中英纯文字对照。原厂提示默认 min_p 有重复风险，需记录循环及可见答复。|
| 4B · [Nanbeige4.3-3B](assets-eval-nanbeige43-3b.json) | 2,793,675,360 | −749,765,952 | 12 月新发布的中英纯文字模型。循环结构和思考模式可能影响 CPU 延时。分别检查快速回答与默认设置。|
| 9B · [Gemma 4 12B QAT](assets-eval-gemma4-12b.json) | 7,150,994,912 | +552,306,368 | Google 原厂 Q4_0 与视觉组件。按盘占用纳入邻近档。专项对照中文说明书、手写标签和表格，不能据参数数量推定更好。|
| 1.7B · [LFM3-VL-2B](assets-eval-lfm3-vl-2b.json) | 1,302,659,680 | −466,060,832 | 原厂 Q4_K_M 与 Q8_0 视觉，容量最小。LFM 许可含商业用途限制，单列评测。|

基线来自 KE 的 Windows 资产清单。Spark-X2.6-1.7B 和 4B 分别为 1,768,720,512 和 3,543,441,312 字节。Qwen3.5-9B 含 F16 视觉共 6,598,688,544 字节。原厂两个 Spark 仓库 12 月 14 日更新后，所用 Q4_K_M 的 SHA-256 和字节仍与现有版本一致。现有 9B 和投影也未改变。近期更新若仅改说明或其他文件，没有重复下载的必要。

## 来源与许可

- [ggml-org 的 4B 转换](https://huggingface.co/ggml-org/Qwen3.5-4B-GGUF/tree/8d43d974efc48399cb58957ad49c8b26bf5a109c) 于 11 月 12 日建仓，底模已有一段时间。[转换标记](https://huggingface.co/ggml-org/Qwen3.5-4B-GGUF/raw/8d43d974efc48399cb58957ad49c8b26bf5a109c/.src_sha) 与 [Qwen 原厂 Apache 2.0 版本](https://huggingface.co/Qwen/Qwen3.5-4B/blob/851bf6e806efd8d0a36b00ddf55e13ccb7b8cd0a/LICENSE) 对应。
- [MiniCPM-V 4.7](https://huggingface.co/openbmb/MiniCPM-V-4.7-1B-gguf/tree/e81247fa2eac0d99e43aeac55da199221959af15)、[MiniCPM5](https://huggingface.co/openbmb/MiniCPM5-2B-GGUF/tree/8ad02b786ab81e33d465e1c80562640c55ab2877)、[Nanbeige4.3](https://huggingface.co/Nanbeige/Nanbeige4.3-3B-GGUF/tree/fe50591c889c2beeb957f0bc39a9bec23783846f) 和 [Gemma 4 QAT](https://huggingface.co/google/gemma-4-12B-it-qat-q4_0-gguf/tree/29d097773436b69ff9feafd636ab4cf873786537) 均由模型发布方提供 GGUF，模型卡标注 Apache 2.0。[Google 授权页](https://ai.google.dev/gemma/docs/gemma_4_license)另列原文。拟发行前应核对通知文件、第三方声明和归属。
- [LiquidAI 许可](https://huggingface.co/LiquidAI/LFM3-VL-2B-GGUF/blob/1add221a5ea6c047fcf1eaaf2d247939d7cf8849/LICENSE) 的第 4、5 节分别限制再分发及商业使用。商业使用涉及年营收门槛，按当时用途和主体复核。
- [核验记录](source-checks.json) 列出每个仓库的固定提交、许可来源、文件元数据，及与基线的容量差。除 4B 转换标记外，所列上游提交用作参考，其余转换时所用的确切源提交未验证。

## 最小对照测试

1. 在干净的 Windows 上先断网。用 [b13267 架构表](https://github.com/ggml-org/llama.cpp/blob/fe1563f36b91a9c99b99e1a347e43edde8e5f880/src/llama-arch.cpp) 和[多模态源码列表](https://github.com/ggml-org/llama.cpp/blob/fe1563f36b91a9c99b99e1a347e43edde8e5f880/tools/mtmd/CMakeLists.txt)对应的同版运行器，分别跑基线和候选。先测 CPU，具备条件再测 CUDA。让原档在原运行器上也跑一次，以区分模型变化与运行器变化。
2. 固定输入、上下文、并发和最长等待时间。文字题包括简繁检索、依据手册回答、单位核对、缺失信息、相互冲突的资料。图像题包括手册警示、模糊小字、截图与表格。用同一份标准答案盲评，仅看用户实际能见到的答复。
3. 按任务记录首次可见回答、完整回答耗时、内存与显存峰值、错读数值或单位、遗漏限定条件、空白、重复、无依据断言。错误读数或凭空补充高风险操作需单独审查。若增加视觉削弱文字保底，可保持独立可选。
4. 以上核查只读了小型元数据、模型卡和许可证。10 个文件的固定版本 API、Git LFS 指针和不跟随重定向的 HEAD 字段一致。没有下载权重，没有完成本机性能、中文质量、图像识别或离线启动测试。
