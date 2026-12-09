# JamMate

JamMate 是 AIAA 3800 的浏览器音乐工作台。你可以用一句话、哼唱、拍手或 MIDI 开场，之后边听边调整乐队。工作台显示每次指令的处理结果，也能导出这场演奏的 WAV。

## 界面演示

![JamMate Studio 演奏界面，显示播放速度、当前和弦、乐队建议和输入栏](docs/assets/jammate-studio.jpg)

截图来自本地运行的 JamMate Studio。画面展示速度调整至 108 BPM 后的合奏。

## 在线使用

> **在线演示当前离线。** JamMate 的 Studio 后端部署在云端 Mac 上，负责会话、编排和音频渲染，在 Mac 上通过 MLX 运行 Magenta RealTime 2，并接入语音识别与语言模型服务。当前云端 Mac 已停机，下方在线链接无法访问属于正常情况。可按[本地启动说明](#在-windows-上启动)体验 Studio。

电脑和手机都用团队邀请链接进入 Studio。首次使用语音时，允许浏览器使用麦克风。看到「在听」后可以说「Hey JamMate」，也可以点麦克风说一句指令。演奏开始后，可以接着说「加一条贝斯，鼓照旧」，在 Inspector 查看执行与实际播放记录。

团队 Studio 默认逐声部渲染并混音。LLM 负责理解指令和编排。启用 MLX 的团队 Mac 会为符合条件的尼龙弦吉他、清音吉他和拨弦贝斯在后台准备单声部 MRT2 乐句。现有伴奏继续演奏。乐句通过音高检查、并与当前节拍和谱面吻合时，才在乐句边界接入。其余按实际配置走 MRT2 采样或 FluidSynth。Inspector 显示生成状态和实际出声音源。「经典整轨对照」可在设置中选用。

团队默认入口走 HTTPS。已经加入团队 Tailscale 的成员也可直接用内网入口，两条入口分别保存登录状态。请在浏览器的新标签页打开团队邀请链接。 [团队站](https://manly-mammary-entree.ngrok-free.dev/team-login) · [Tailscale 入口](https://cx25mac-mini.tail413e5b.ts.net/team-login)

## 在 Windows 上启动

用 Python 3.12 在 PowerShell 里运行。首次试用只需要本地规则和内置合成器。

```powershell
git clone https://github.com/3123738092/aiaa3800_jammate.git
cd aiaa3800_jammate
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]" -c requirements-input.lock.txt
.\.venv\Scripts\python.exe -m jammate.input_server --port 4188
```

打开 [Studio](http://127.0.0.1:4188/jam.html)，先确认唱机屏幕显示「已连接乐队」。如果端口已经被旧版本占用，可以改用 `--port 4199`，再打开 [4199 上的 Studio](http://127.0.0.1:4199/jam.html)。

多人从浏览器联调时，参照 [Mac 团队测试环境](docs/TEAM_TEST_MAC.md) 配置 HTTPS 入口、语音模型和 MRT2 验收。

团队开发只需在自己的检出运行 `python scripts/team_frontend.py`，并粘贴团队邀请链接。浏览器加载本机的前端，语音、Agent、编排和渲染都在 Mac 上运行。合入 `main` 后，Mac 会检查并自动部署对应提交。

### 试用独立声部

配置 FluidSynth 后，设置 `JAMMATE_COMPONENT_PREVIEW=1` 并启动服务。Studio 的设置会显示「播放模式」，也可以直接使用 `/jam.html?arrangement=components`。每个声部从自己的谱面渲染，再按小节混音。Inspector 的实际渲染输出记录每轨的音源、音符数和 PCM 摘要。

随源码提供的 GM 24 采样取自 Demo 的 MRT2 尼龙弦吉他原声，用实时谱面重演。可用 `JAMMATE_COMPONENT_BANKS` 指定其他采样库，例如团队的 GM 33 拨弦贝斯库。多个路径以系统路径分隔符连接。覆盖范围外的单音由 SoundFont 演奏。可通过 `JAMMATE_COMPONENT_MRT2=0` 停用后台乐句生成，独立声部继续播放。

可用 `JAMMATE_COMPONENT_LLM_DEFAULT` 为独立声部指定已配置的模型后端。Studio 会记住两种播放模式各自的模型选择。

演奏时说「每 4 小节加个过门」或「每 8 小节加个过门」即可在对应乐句末尾加一次短过门。用「取消鼓过门」关闭定期过门。运行日志逐小节记录实际加花。

鼓组演奏时可以说「鼓来个短过门」。Studio 在下个可用小节末尾叠加几下通鼓，保留原鼓点和其他声部，Inspector 记录那一个小节的 `FILL` 生效回执。

## 试一轮 Jam

1. **开场。** 在输入栏发送「来个鼓点」，或者点唱机的播放键开始全乐队伴奏。也可以空等约 8 秒，看看乐队是否提议一个短鼓点或旋律。点「试试」才会采用提议。
2. **边听边改。** 演奏时发送「鼓少一点」。如果只想对一个声部说话，先左右切换到对应乐器，再点乐器名称，把它设为输入目标。演奏中可说「换到 3/4 拍」，或在速度面板直接选拍号，变更在可用小节生效。
3. **看结果。** 输入栏上方显示乐队回应。右上角「运行日志」可以查看输入、编排、渲染和播放回执。实际应用后，唱机与和声屏才更新相应的演奏状态。
4. **保留演奏。** 播放后可点「导出演奏 WAV」。唱机键负责暂停或继续。在「设置」里可以结束会话，或进入经典工作台比较其他音频后端。

### 还可以怎么输入

| 输入 | 在 Studio 里怎么用 |
| --- | --- |
| **说话** | 语音服务和浏览器权限就绪时，工作台打开后自动监听。说「Hey JamMate」，听到「我在」再说指令。叫「Hey 节奏组」「Hey 旋律组」会切到相应乐器。停顿后自动提交。 |
| **哼唱、拍手** | 选对应模式，点麦克风开始，再点一次结束。音频作为素材放进输入栏，可先试听，再单独发送或附上一句说明。 |
| **屏幕鼓垫** | 在节奏组点「录入鼓型」，默认使用左边显示的 BPM。勾选「四击定速」时先均匀敲四下，第五下开始记录鼓型。敲完点「完成」「加入输入」再发送。完整敲击保留在输入日志，伴奏循环使用首小节。 |
| **键盘、MIDI** | 在旋律组点「录入旋律」，用屏幕琴键或通过「连接 MIDI」接上的外部键盘演奏。点「完成」和「加入输入」，再提交。已有 `.mid` / `.midi` 文件可通过附件导入。 |

文字和 MIDI 可以直接试。哼唱、拍手录音需要浏览器麦克风权限。说话模式另外需要听写服务。开启唤醒后，有声音的片段会发送给听写服务来判断是否叫了乐队。没有唤醒词的普通讲话不会作为乐队指令提交。关闭麦克风或切出页面会停止收音。

## 接语音和大模型

第一次接云服务时，在仓库根目录安装依赖。以下命令请在启动 Studio 服务的同一个 PowerShell 窗口执行。

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[llm]"
if (-not (Test-Path xfyun-asr.secrets.json)) { Copy-Item xfyun-asr.example.json xfyun-asr.secrets.json }
```

- **讯飞听写。** 在 `xfyun-asr.secrets.json` 中填写流式听写服务的 `app_id`、`api_key` 和 `api_secret`。如果已有文件，直接检查现有配置即可。也可用 `JAMMATE_XFYUN_ASR_CONFIG` 指向其他位置。有百炼密钥时，可以设置 `$env:JAMMATE_ASR_PRIMARY = "qwen"` 优先使用带音乐词表的 Qwen-Audio，失败时回退讯飞。默认使用讯飞，有百炼密钥时才启用备用。
- **ChatAnywhere Agent。** 创建 `chatanywhere-llm.secrets.json`，填写自己的密钥和有权限的模型。当前联调使用 `gpt-5.4-mini`。在启动前设定 `$env:JAMMATE_LLM_CONFIG = (Resolve-Path .\chatanywhere-llm.secrets.json).Path`。

```json
{
  "api_key": "填写你自己的密钥",
  "base_url": "https://api.chatanywhere.tech/v1",
  "api": "chat_completions",
  "model": "gpt-5.4-mini",
  "reasoning_effort": "none",
  "timeout_s": 28
}
```

`*.secrets.json` 已被 Git 忽略。填好配置后启动或重启服务，在「设置」查看语音和模型状态。Studio 检测到模型配置时默认使用「大模型 Agent」。要只试本地规则，可以切回「本地规则」。语音用户的音频由听写服务处理，大模型收到的是转写后的指令。

### Studio 默认配置

| 选项 | 负责什么 |
| --- | --- |
| **指令处理** | 大模型 Agent 根据用户输入和当前演奏决定改什么。 |
| **音符编排** | 适用的计划由大模型编排具体音符。明确的拍号、混音等动作仍走确定性路径。 |
| **声音** | 内置合成器持续播放，MRT2 在后台生成可单独播放的试听。 |

团队 Studio 默认使用大模型 Agent、大模型编排和 MRT2 流式伴奏。BandPlan 编排后的音符和鼓活动作为 MRT2 条件，浏览器直接播放生成的 PCM。没有启用流式模型的本地工作台使用内置合成器。FluidSynth 和离线试听可在经典工作台单独测试。详见 [MRT2 与 FluidSynth 文档](docs/MRT2_BACKEND.md)。

## 交互与联调

```text
文字 / 听写 / 音频 / MIDI → InputEvent
InputEvent + 当前 JamState → 指令处理 → BandPlan
BandPlan → 音符编排 → 音频渲染 → 小节播放回执
```

- 「已提交」表示服务收到输入。处理中的计划可能要等到可用的小节才生效。以「已完成」和日志中的播放回执核实实际变更。
- 空闲时的乐队提议由用户决定是否采用。开场只给一个短鼓点或旋律，演奏中接受的建议由后端安排到可用小节。
- 要查看原键盘和旧版日志，从「设置」打开经典工作台。更多交互细节见 [Studio 操作说明](docs/JAM_STUDIO_UI.md)。

## 独立创作页面与试听样例

首页的「从旋律出发」「从律动出发」「从一句话出发」仍可单独试用。运行这几条流程需要额外构建 `web/baseline` 和 `web/optimized`，完成后可用 `start-input-lab.cmd` 打开首页。两套前端的构建命令、历史基线与验收步骤见 [输入工作台运行说明](docs/integration/RUN.md)。

| 示例 | 试听 |
| --- | --- |
| 哼唱与变奏 | [原录音](examples/creation/humming-source.wav) · [变奏](examples/creation/humming.wav) |
| 拍手与节奏编排 | [跟随](examples/reference-creation/rhythm-follow.wav) · [加花](examples/reference-creation/rhythm-vary.wav) · [简化](examples/reference-creation/rhythm-simplify.wav) |
| 文字开场与调整 | [第一段](examples/reference-creation/text-first.wav) · [调整后](examples/reference-creation/text-adjusted.wav) |

经典工作台的总麦克风还可配置单独的意图分类器，模板见 [audio-router.example.json](audio-router.example.json)。团队原版命令行与研发记录见 [历史 README](https://github.com/3123738092/aiaa3800_jammate/blob/a63a0f5f579cbc36ed0dfa31874c8888e4873cbd/README.md)。
