# 语音链路原型（AG2 / S4 + S5）

> 一句话：**先在电脑上把「叫醒 → 听懂 → 说出来」跑通**，这三段将来要原样搬进 `VoiceVM`（Qt）。
> 全部本地推理，声音不出设备——这是 S4「全天候监听」的硬要求。

## 为什么先用 Python 而不是直接写 C++

Qt 那边的 `VoiceVM` 一上来就要同时对付：C++ 绑定、模型文件打包、安卓权限、前台服务。
把「模型能不能跑通」和「App 怎么调它」拆开，先证明前者，再解决后者。
这三个脚本跑出来的行为，就是 `VoiceVM` 要复现的行为。

## 装什么

```bash
pip install sherpa-onnx sounddevice numpy
python download_models.py        # 三个模型，共约 210 MB，走 hf-mirror
python selftest.py               # 不用麦克风、不用说话，自检三块都通
```

`selftest.py` 的做法是：**合成「小伴小伴」→ 喂给唤醒词模型（应命中）→ 再喂给识别模型（应出字）**。
它不需要人说话，所以可以在任何机器上跑，用来确认"模型装对了"。

## 四个脚本

| 文件 | 干什么 | 对应 § |
|---|---|---|
| `asr_demo.py` | 说话 → 文字 | S4 的识别段 |
| `tts_demo.py` | 文字 → 说话 | S5 播报 |
| `kws_demo.py` | 只等「小伴小伴」「救命」两个词 | S4 唤醒词 / ADR-0001 呼救词 |
| `dialog_demo.py` | 完整闭环：喊小伴 → 应一声 → 听一句 → 念回一句 | S4 + S5 合起来 |

用麦克风：

```bash
python asr_demo.py mic 5         # 录 5 秒再识别
python tts_demo.py "该吃药了"     # 念一句
python kws_demo.py               # 待机，喊「小伴小伴」
python dialog_demo.py            # 全流程
```

不用麦克风（CI / 无麦克风的台式机）：

```bash
python asr_demo.py file 你的录音.wav
python kws_demo.py test wake_test.wav
python selftest.py
```

## 三个模型

| 用途 | 模型 | 大小 | 来源 |
|---|---|---|---|
| 识别 | paraformer-zh-small | 78 MB | `csukuangfj/sherpa-onnx-paraformer-zh-small-2024-03-09` |
| 合成 | vits-zh-ll | 116 MB | `csukuangfj/sherpa-onnx-vits-zh-ll` |
| 唤醒词 | kws-zipformer-wenetspeech-3.3M (mobile) | 15 MB | sherpa-onnx `kws-models` release |

**都不进 git。** 仓库里只放 `download_models.py`，clone 完跑一次即可。

## 唤醒词怎么改

`kws_demo.py` 顶部的 `KEYWORDS`，一行一个：

```
x iǎo b àn x iǎo b àn @小伴小伴
j iù m ìng              @救命
```

左边是**拼音音素**（按模型 `tokens.txt` 里的写法，声母韵母分开），右边 `@` 后面是给人看的字。
换唤醒词只改左边拼音；改完必须重新跑 `selftest.py`，因为阈值要重新调。

阈值在 `keywords_threshold`：

- 太严（认不出真人说话）→ 调小，例如 0.05
- 太松（没喊它也醒）→ 调大，例如 0.3

验收标准是「电视背景音下误唤醒 ≤1 次/小时」，这个只能靠真人拿电视测，脚本测不了。

## 已验证的（2026-12-11）

| 项 | 做法 | 结果 |
|---|---|---|
| 识别 | 官方测试音频 | 输出通顺中文 |
| 合成 | 生成「该吃药了，早上八点。」 | 1.7 秒音频，正常播放 |
| 唤醒词 | 用合成音喂 KWS | 命中「小伴小伴」 |
| 不误触发 | 拿不含唤醒词的长句喂 KWS | 无命中 |

### 一个必须知道的坑：同音字

自检里把合成的「小伴小伴」喂给识别模型，出来的是 **「小班小班」**。

这不是模型坏了，是「伴 / 班 / 半 / 办」全读 `bàn`，没有上下文就分不出来。

影响分两面：

- **唤醒没问题**：KWS 走的是拼音音素，`b àn` 就是 `b àn`，写成哪个字都命中；
- **对话文本有问题**：识别结果直接喂给 agent，agent 会看到错字。

所以 `utteranceRecognized` 送给 AG1 之前，要么按拼音做一次归一化，要么让 agent 侧对同音字容错。
这条是端上要处理的，云端不管。

## 还没做的

1. **搬进 Qt**：`VoiceVM` 的 `utteranceRecognized` / `say()` 两个口子，见 §3.1
2. **灭屏继续听**：安卓前台服务（`ListenService`），W3
3. **2 男 2 女发音人**：目前 vits-zh-ll 是单一音色，要多音色得再下几个模型或换多说话人模型
4. **流式识别**：现在是「录完再识别」，`dialog_demo.py` 里 2 秒一段轮询；真机上要换流式模型，边说边出字
5. **把识别结果接到 agent**：`utteranceRecognized` → `AssistantVM.ask()`

## 和云端的交界

语音本身不上云（本地识别）。**只有对话记录**会按 `PUT /v1/companion/snapshot` 上传，
那是 AG1 和云组（CL1）这条线，见 `docs/陪伴记录_端上对接_给AG1.md`。
换句话说：**语音链路出的是「一句话的文字」，后面的存档不归这里管。**
