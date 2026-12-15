# 用 XOR 校验文件修复局部损坏

这是一个可选实验。保留一份完好的独立副本仍是首选，操作见 [双副本恢复](INTEGRITY.md)。当手边只剩一份受损资料时，事先制作的 XOR 文件可以修复部分损坏。**每组最多丢一个数据块。** 两个不同块落在同一组就会停止。存储开销约 6.26% 不代表可修复任意 6.26% 的损坏。

## 需要保留什么

- 可信的 `ke-integrity-v1` 分块清单及其独立 SHA-256。制作方法见 [验盘说明](INTEGRITY.md)。
- 与这份清单严格匹配的 XOR 校验文件，以及创建时输出的 `parity_sha256`。两项摘要可以抄录或打印。受损后重新计算的摘要不能充当可信基准。
- 放在同一目录下的 `ke_parity.py`、`ke_integrity.py` 和本地 Python 3.9+。不需联网或第三方库。

校验文件可能泄露部分原文，按原资料的隐私和许可要求保存。尽量放在另一块物理介质上。若数据和校验文件随同一块介质丢失，或整个原盘不可访问，就不能用它还原整盘。规划时另计清单和文件系统开销。

**只有 `check/` 的离线接收包**请从接收包根目录运行 `.\check\ke_parity.py`。它会自动加载同目录的 `.\check\ke_integrity.py`。运行前用 PowerShell 的 `Get-FileHash -Algorithm SHA256` 分别核对这两个脚本，与独立可信的交接记录逐一比对。**已经离线封存的副本直接跳到下文的 [验证与恢复](#验证与恢复)**，不要从受损盘重建清单、重新生成 XOR 文件或用刚计算出的摘要替代原有记录。

源码仓库使用 `.\scripts\ke_parity.py` 和 `.\scripts\ke_integrity.py`。下文制作示例在仓库根目录执行，恢复示例在离线接收包根目录执行。在源码仓库中恢复时，把恢复示例中的 `.\check\` 换成 `.\scripts\`。

## 先估算，再从完好资料创建

下列 PowerShell 路径仅作示例，先准备好独立的父目录。分块清单和 XOR 文件都放在受控目录之外。关闭可能更改文件的程序，操作期间保持介质连接。

```powershell
$source = 'C:\KE-lab\release'
$inventory = 'C:\KE-lab\checks\blocks.json'
$xorFile = 'C:\KE-lab\checks\release.xor'
$pin = Read-Host '输入独立保存的分块清单 SHA-256'
python -B .\scripts\ke_parity.py plan $inventory --sha256 $pin
```

`plan` 只读取清单。核对 `parity_bytes` 和 `recovery_output_bytes`。前者是校验文件的精确字节数，后者是恢复到新目录所需的完整文件内容大小。`guaranteed_run_bytes` 是保守保证，适用于**仅有一段连续逻辑字节受损**、清单与校验文件完好且其他内容可读的情形。物理扇区与逻辑顺序可能不同。

| 受控文件合计 | 校验文件 | 任意起点单段损坏的保守保证 |
|---:|---:|---:|
| 35,000 B | 2,760 B | 1 B |
| 1 MiB | 67,644 B | 49,153 B |
| 1 GiB | 67,239,996 B | 9,175,041 B |
| 460,000,000,000 B | 28,806,161,875 B | 9,961,435 B |

这些是按格式计算的容量，实际以清单为准。几万字节的小册直接另存完整副本更简单。大型校验文件可能超过 4 GiB，请选择能容纳该单个文件的介质。在上面完成估算的同一 PowerShell 窗口中，继续使用刚才的 `$source`、`$inventory`、`$xorFile` 和 `$pin`。

```powershell
python -B .\scripts\ke_parity.py create $source $inventory $xorFile --sha256 $pin
```

创建会顺序读取全部清单项，核对大小、原 8 MiB 分块及整文件 SHA-256，再回读校验文件。看到退出码 0 后，另外保管输出中的 `parity_sha256`。目标文件已存在时会拒绝覆盖。

## 验证与恢复

在离线接收包根目录打开 PowerShell。按提示填写实际文件路径和交接时另存的摘要。只想核对外部清单和 XOR 文件时，执行这一段即可。

```powershell
$inventory = Read-Host '输入 ke-integrity-v1 分块清单的完整路径'
$xorFile = Read-Host '输入同版 XOR 校验文件的完整路径'
$pin = Read-Host '输入封存时独立保存的分块清单 SHA-256'
$xorPin = Read-Host '输入创建时独立保存的校验文件 SHA-256'
python -B .\check\ke_parity.py verify $inventory $xorFile --sha256 $pin --parity-sha256 $xorPin
if ($LASTEXITCODE -ne 0) { throw '外部文件未通过核对，请保留原件并核实交接记录。' }
```

要恢复资料，在同一窗口沿用上一段的 `$inventory`、`$xorFile`、`$pin` 和 `$xorPin`。若直接运行 `recover`，先执行上一段开头的四行变量赋值。新目录的父目录须已存在。

```powershell
$source = Read-Host '输入受损 KE 副本目录的完整路径'
$new = Read-Host '输入尚不存在的新目标目录完整路径'
python -B .\check\ke_parity.py recover $source $inventory $xorFile $new --sha256 $pin --parity-sha256 $xorPin
if ($LASTEXITCODE -eq 0) {
    python -B .\check\ke_integrity.py verify $new $inventory --sha256 $pin
}
```

- `verify` 仅检查两份外部文件的可信摘要、格式和相互绑定关系。要检查源盘本身，请用 [验盘工具](INTEGRITY.md)。
- `recover` 会自行重复可信检查，按清单顺序只读源文件。缺失、短读和读取错误保留原位置。每组检查 XOR 等式，有一个坏块时重建并比对块摘要。输出 `repaired_blocks` 为重建的逻辑块数，`reconstructed_bytes` 包括这些块内的完好部分。
- 整套内容先写入新目标旁的临时目录，修复后逐文件重新读取并核对原 8 MiB 分块及整文件摘要，全部通过才使用目标目录名。不会就地改写原件。目标必须不存在，且各输入输出路径互不包含。未列入分块清单的个人资料不会复制或恢复。
- 成功返回 0。失败返回 2，并向标准错误输出 JSON。遇到同组多个坏块、摘要不符或路径异常时保留原件，使用另一份同版资料尝试双副本恢复。断电可能留下 `.ke-xor-*` 临时目录，不可当作成品。

## 文件格式与修复边界

按清单中 `files` 的原顺序拼接各文件的预期字节区间，不实际生成拼接文件。小文件共享块，空文件只由原清单记录。块编号从 0 开始。以 `T` 表示总字节数，`ceil` 和 `floor` 为向上和向下取整。

```text
S = max(1, min(4, floor(T / 65536)), ceil(T / 4194304))
B = max(1, ceil(T / (16 × S)))       每块最多 256 KiB
N = ceil(T / B)                      数据块数
G = ceil(N / 16)                     异或组数
W = ceil(G / 40)                     窗口数
校验文件字节数 = 60 + 32 × N + B × G
```

非空数据的 `G` 组均分到 `W` 个窗口，余数组依次放入前面的窗口。宽度为 `w` 组的窗口依次接收最多 `16 × w` 个块，窗口内第 `i` 块归到 `i mod w` 组。例如宽度为 4 时，块 0 与块 1 分属不同组，可以同时修复。块 0 与块 4 属于同一组，若都坏就会失败。任意连续 `min(w)` 个数据块在各自窗口内不会同组，故单段保证为 `(min(w) − 1) × B + 1` 字节。空数据的保证值为 0。

60 字节文件头按小端 `<8s32sQIII` 编码，依次是 `KEXOR1\r\n`、清单原始 32 字节 SHA-256、`T`、`B`、16 和 40。随后每个窗口先连续写各数据块的原始 32 字节 SHA-256，再按组号顺序写各组的 `B` 字节 XOR。最终短块按实际长度计算摘要，参与 XOR 时在右侧补零。每组的校验块与其他完好数据块再次异或即得到丢失的块。

每个窗口至多持有 40 份 256 KiB 异或状态，原始状态量不超过 10 MiB。实际进程另需清单、Python 对象与读写缓冲。创建时需读一遍源资料和一遍校验文件。恢复时需读两遍校验文件、读源资料、写完整副本并回读副本。没有断点续作功能。

```powershell
python -B -m unittest discover -s tests -p "test_ke_parity.py" -v
```

回归测试使用合成样本。容量上限通过计算检查，未据此推断大盘、真实坏扇区或断电恢复已经验收。
