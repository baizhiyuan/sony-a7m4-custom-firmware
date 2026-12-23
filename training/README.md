# LUT 训练方法、模型与大色卡

[English](README.en.md) · [AI Agent 执行指南](../docs/custom-lut-training/AGENT_TRAINING.md) · [M4 模型](MODEL.md) · [大色卡与目标数据](DATASETS.md)

让 AI Agent 使用冻结的 M4 电脑模型，读取同一份 RAW 与目标颜色，反复搜索相机支持的原生参数，最后生成可导入自定义 LUT 菜单的 JSON。已有模型覆盖范围内的参数迭代在电脑完成，不需要每轮导入相机重新拍摄。

支持不同来源的色彩 LUT 和全局调色配方。将提供的索尼大色卡应用目标效果后导出 TIFF，即可作为新滤镜的训练目标。素材中的 12 款富士目标可作为现成示例。

本目录提供研究代码和命令入口，便于 Agent 读取、组合和适配；没有桌面训练软件。模型权重、大色卡 RAW 和目标采样作为独立素材附件提供，不混入源码历史。Sony 软件文件由使用者自行取得。

## 准备什么

| 内容 | 取得方式 |
|---|---|
| 本目录及第三方源码 | 克隆本仓库；保留 `third_party` 的许可 |
| 冻结模型和大色卡素材 | 项目 [Releases](https://github.com/Erlla/sony-a7m4-custom-firmware/releases) 的独立训练素材附件；组成及身份见 [模型](MODEL.md)与[数据](DATASETS.md) |
| Sony Edit 参考文件 | 自行取得匹配身份的 macOS Edit 通用二进制及 `srsettings0000.tbl`；Windows 下只读取常量，不运行该程序 |
| 滤镜起点 | 可以没有：不写 `--native` 时从索尼“标准”外观开始，它的参数从自己的 A7M4 拍的任意一张 ARW 读出。也可用已有合法 M4 JSON；成品滤镜包仍从 Releases 单独取得 |
| 自己的目标风格 | 3D LUT（`.cube`）、同源目标 TIFF，或 Agent 根据明确的处理配方生成目标；本素材另含 12 款既有富士目标采样 |

## 环境与入口

Windows x64、Python 3.12 为本次整理验证环境。安装 `requirements.txt`，按 PyTorch 官方说明选择匹配本机的 CPU／CUDA 构建。正式 CUDA RGB16 回放还需要 CUDA Toolkit 的 NVRTC；也可以显式选择 CPU。不会安装相机驱动或访问 USB。

Linux x64 可用 CPU 运行（`--device cpu`）：已用 12 款富士滤镜复算[公开评估](../docs/custom-lut-training/README.md)，平均误差一致；Linux 上的 CUDA 未测试。

```powershell
python -m pip install -r training/requirements.txt
```

在仓库根目录运行。以下路径是使用者实际素材所在位置，不要求复制到源码目录：

```powershell
$assets = 'D:\M4-training-assets'
$edit = 'D:\Sony-reference\Edit'
$sr = 'D:\Sony-reference\srsettings0000.tbl'

python training/run.py doctor --assets $assets --sony-edit $edit --srsettings $sr

# 同一张大色卡 RAW＋起始 JSON → 与自己的目标 TIFF 比较
python training/run.py render-chart --assets $assets --sony-edit $edit --srsettings $sr `
  --native 'D:\looks\my-look.json' --target-tiff 'D:\targets\my-look.tif' --output 'D:\runs\baseline'

# 普通 M4 RAW＋JSON → 预测机内处理结果；不增加镜头校正
python training/run.py render --assets $assets --sony-edit $edit --srsettings $sr `
  --raw 'D:\photos\scene.ARW' --native 'D:\looks\my-look.json' --output 'D:\runs\scene'
```

## 直接转换 .cube LUT

`--target-cube` 直接读取 3D LUT，不需要调色软件、目标 TIFF 和起始 JSON：

```powershell
python training/run.py fit-chart --assets $assets --sony-edit $edit --srsettings $sr `
  --raw 'D:\photos\any.ARW' --target-cube 'D:\LUT\my-look.cube' --output 'D:\runs\my-look'
```

`--raw` 填自己的 A7M4 拍的任意一张 ARW，拍了什么都可以，命令只从中读出索尼“标准”外观的颜色参数。不能用大色卡代替：它是 A7R5 的文件，里面的参数属于 A7R5。

滤镜名默认用文件名，太长时会截短，可用 `--name` 指定。输出的 `candidate.json` 就是可导入相机的滤镜候选。

LUT 只规定“什么颜色变成什么颜色”，因此要知道它是给哪种画面做的：

| LUT 的用途 | 参数 | 目标颜色 |
|---|---|---|
| 成品画面（Rec.709／sRGB 的照片、视频） | 不用加 | 索尼“标准”外观的画面套上 LUT |
| S-Log3／S-Gamut3.Cine 素材 | `--cube-input slog3` | 由 RAW 的线性数值算出 S-Log3 信号，再套上 LUT |

没有写 `--cube-input` 时，命令按色调、标题和文件名判断 LUT 是不是给 Log 素材做的，看起来是就停下来提示。这种判断可能漏掉，所以开始计算前会显示按哪种画面处理，请核对。其他 Log 格式（Canon Log、F-Log、V-Log、Apple Log 等）不支持，请换用同款的 Rec.709 或 S-Log3 版本。S-Log3 在中灰以上的范围比照片多约两档，换算时逐渐拉长照片的高光，让照片的白对应 LUT 的白。

LUT 不含颗粒、柔焦等效果。完全过曝的高光保持中性白，LUT 给这部分染的颜色不会带进滤镜。非常鲜艳的颜色和接近纯白的亮部误差更大。命令结束时显示色卡的平均误差和 P95，误差过大时会提醒。转换结果仍是色卡候选，采用前按[执行指南](../docs/custom-lut-training/AGENT_TRAINING.md)检查真实照片和渐变。

### 不用起始滤镜的整体拟合

不写 `--native` 时，`fit-chart` 从 `--raw` 的照片读出索尼“标准”外观作起点，把矩阵、色差增益、Gamma 和 1215 项网格一起拟合。这也适用于 `--film` 和 `--target-tiff`。写了 `--native` 则只优化该滤镜的网格，其余参数不变。

大色卡里鲜艳颜色极多，肤色这类柔和颜色很少，照片正好相反。因此整体拟合按颜色在照片里的常见程度给色块加权，灰阶和 ColorChecker 24 色的比重最高，偏色在这些地方最容易看出来。代价是非常鲜艳的颜色误差更大。

第一次运行要先计算一张颜色表并存盘，CPU 上约需 2 分钟，内存峰值约 1.2 GB。之后每个滤镜约 20 秒、0.7 GB（CPU 单线程）。

大色卡 99,372 个颜色的模拟误差（ΔE00，2026-12-24，默认参数）：

| 目标 | 数量 | 全部色块平均 | 全部色块 P95 | 24 色平均 |
|---|---:|---:|---:|---:|
| 自编的成品画面 LUT：对比、冷暖、褪色、黑白等 | 10 | 0.21–0.84 | 0.52–2.39 | 0.16–0.69 |
| S-Log3 胶片模拟 LUT | 12 | 1.10–1.94 | 2.66–4.99 | 0.62–1.17 |
| 本仓库的 12 个富士目标（`--film`） | 12 | 0.89–1.99 | 2.48–5.14 | 0.82–1.38 |

这些数字只说明电脑模拟中的色卡，不是实拍结果。

## 应用自己的 LUT 并训练

目标包含调色软件的显影效果，或除 LUT 外还有其他调整时，用下面的 TIFF 方式。

1. 在支持该合成 RAW 的调色软件中打开素材里的 `charts/SONY-v4.5-100MP-5300K.ARW`。
2. 固定显影配置、拍摄时白平衡和曝光设置，关闭自动调色、镜头几何校正及局部效果。按 LUT 要求设置输入色域和曲线，再应用 LUT 或自己的全局调色配方。软件的基础显影效果也包含在目标中。
3. 转换为 sRGB，导出合并后的 **16 位 RGB TIFF，11648×8736，原方向和色块布局**，嵌入 sRGB ICC（按配置文件的实际效果判断，不看名称）。支持无压缩、ZIP 和 LZW。保留每块 32×32 像素的位置，软件有效裁切有差异时先核对布局。详细要求见[目标数据](DATASETS.md)。
4. 把目标 TIFF 和配方交给 Agent，先比较起点，再运行下面的拟合命令。

下面的命令用 `--native` 指定起点，只优化网格，并对导出的整数 JSON 正式重算。自定义 TIFF 路径生成独立滤镜 ID，便于与起始滤镜共存。

```powershell
python training/run.py fit-chart --assets $assets --sony-edit $edit --srsettings $sr `
  --native 'D:\looks\my-look.json' --target-tiff 'D:\targets\my-look.tif' --name 'My look' `
  --target-notes 'Global LUT, matching input space, as-shot WB, exposure 0, sRGB export' `
  --qualification aggregate --steps 1800 --trust 16 --output 'D:\runs\my-look-proposal'
```

`--target-notes` 记录实际软件、LUT、输入空间、白平衡和曝光配方。TIFF 缺少 ICC 时，可以在确认导出确为 sRGB 后加 `--assume-srgb`，该确认会写入记录。带其他 ICC 的文件需在调色软件中转换后导出。

| 输出 | 内容 |
|---|---|
| `candidate.json` | 可解析、可编译的滤镜候选 |
| `target.json` | 目标 TIFF 或 LUT 的身份、输入空间、采样规则和配方备注 |
| `fit.json` | 起点与候选误差、优化记录、色卡判定和局部退步统计 |
| `paired_outputs.npz` | 完整色卡的目标、起点、候选颜色与逐色误差 |
| `receipt.json` | 本轮输入、目标、模型与结果记录 |

`--qualification aggregate` 要求平均 ΔE00 降低、P95 不高于起点加 1e-4，同时报告退步色块数量、最大逐色退步及整体最大误差。适合允许颜色间取舍的新风格拟合，也是不写 `--native` 时的默认规则。写了 `--native` 时默认 `per-colour`，要求平均误差降低且每个色块均不超过起点误差加 1e-4。选定规则后保持本轮参考固定。

`chart_candidate_qualified` 表示所选色卡规则是否通过。Agent 结合[执行指南](../docs/custom-lut-training/AGENT_TRAINING.md)中的真实照片和渐变检查决定最终采用，`candidate_accepted` 保留为 `false`，实机结果另行记录。

已有富士目标继续使用 `--film CC` 等键。`--film`、`--target-tiff`、`--target-cube` 只能选一个，都省略时沿用 CC。自定义 TIFF 训练只需要共享模型、索尼输入及自己的目标图。

全局色相、饱和度、曲线和颜色映射适用于此流程。颗粒、柔焦、局部蒙版及依赖人物识别的效果需要图像空间或场景信息，超出均匀色块拟合的表达范围。复现精度受相机参数、模型覆盖与目标色域影响。

## 当前方法

1. 冻结相机模型、输入、目标及其白平衡／曝光设置，测量起点。
2. 已有接近目标的滤镜时，优先拟合 `3×5×9×9`、共 1215 项 `−64～63` 整数网格；没有起点时用上面的整体拟合。保持拍照与预览两分支一致。
3. 用 ΔE00、P95／最大尾差、中性暗部、肤色阴影和连续性共同选型，RGB 直方图作辅助检查。
4. 对残差难以改善的风格，测量原生 Gamma／矩阵／基础系数响应，联合有符号整数搜索。代码提供 116 个精选原生方向及 MILP 提案函数。
5. 从实际导出的 JSON 重载，重新执行正式 `129³` 表和 RGB16 内核，检查全部保护数据后再采用。

`source/response_network.py` 是冻结的相机网格响应，不是要为每款滤镜重新训练的网络。`source/fit_grid.py` 优化网格，`source/native_fit.py` 同时优化全部颜色参数，两者改变的都是滤镜；`source/integer_search.py` 只产生提案，必须重新渲染验证。原生参数改变后重算原生前段；只改网格时可复用相同前段。

## 模拟范围

原生前段基于 Sony Look Bridge 的 Edit 显式算术，后接已标定的 M4 桥接与网格响应。运行时不需要打开 Sony 软件，也不需要连接相机。网格仍包含由 M4 实拍标定的经验模型，不是已证明逐位等价的完整 BIONZ 硬件复刻。

新风格通常复用已有 RAW／目标、大色卡和模型即可离线迭代。改变机型，或引入模型未覆盖的 ISO、白平衡、菜单微调及大幅原生上下文时，需补充覆盖证据；集中实机确认可留作最终验证，不插入每轮搜索。

感谢 [Hearts-Ace/sony-a7r5-custom-firmware](https://github.com/Hearts-Ace/sony-a7r5-custom-firmware) 的作者 **Hearts-Ace 对训练方法的大力支持**，以及原生参数、网格优化与合成大色卡研究。感谢 [751K/sony-look-bridge](https://github.com/751K/sony-look-bridge) 提供原生显影算子的研究和 MIT 实现。归属与范围见[第三方说明](../THIRD_PARTY_NOTICES.md)。
