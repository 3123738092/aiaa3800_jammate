# JamMate 三轮文字交互 benchmark

80 场、240 条中文指令。每场从空白 Studio 发送第一句文字，再在同一次演奏里修改两次。节奏、韵律与和声、乐器编排、混合指令各有 10 个创作任务，每个任务都用口语和术语分别演奏一次。

- [可阅读题库](三轮对话题库.md) · [机器可读输入](dialogues.jsonl) · [逐轮验收条件](rubric.csv) · [评测方案](评测方案.md)
- [补跑后总体报告](补跑后总体报告.md) · [240 轮输入、意图判定、谱面子项与试听路径](补跑后逐轮总表.csv)
- [正式首跑](运行01/实测报告.md) · [五场完整复跑](不可判五场复跑_20261201_120801/复测结果.md) · [单独的采集中断补测](采集中断补测/补测记录.md)

## 测试的是哪个实现

产品运行在团队 Mac。三批的服务快照均返回版本 [f08db03](https://github.com/3123738092/aiaa3800_jammate/commit/f08db032423ad96c3a17862597bc3463043b0b23)。本地 Chromium 经真实网页发送输入，下载服务端生成的四小节音频。开场请求使用 `agent=llm`、`arranger=llm_all` 和 `renderer=mrt2_stream`。产品可对具体指令选择快速决策与规则编排。对应的请求、实际路由、决策计划、JamState、播放回执和音源小节记录均可在每场的 trace.json 中查阅。

## 结果

75 场首跑与 5 场完整复跑各自按场保留，保证三轮来自同一 session。离线意图复核为 189/240 完全符合，47/240 部分符合，4/240 误解。口语版为 86/120，术语版为 103/120。首次尝试有 76/80 场收齐三轮录音。独立听评另计。

## 试听与复算

在本目录下载[原始网页音频分片 ZIP](https://github.com/3123738092/aiaa3800_jammate/releases/download/text-jam80-v2/text-jam80-v2-stream-audio.zip)。Python 3.11 或更新版本可运行以下命令。还原工具按 audio.sha256 核对下载内容，并按原顺序拼接每一轮的四小节音频。各报告和 CSV 的 WAV 路径即可在本地打开。首跑使用运行01/三轮试听.html，也可以直接试听复跑报告里的 WAV。

```bash
python -m pip install numpy soundfile
python restore_audio.py text-jam80-v2-stream-audio.zip
python check_run.py 运行01
python merge_results.py
```

merge_results.py 从两次评分表及复跑判读依据重建 240 轮总表。正式首跑的详细证据和表格还可依评测方案重新汇总。全部 246 段 WAV 涵盖首跑 228 段、单独补测 3 段以及五场复跑 15 段。主结果从中选用 240 段。

## 实跑网站

安装 requests、playwright 并运行 `python -m playwright install chromium`。设置环境变量 `JAMMATE_STUDIO_URL` 为自己的 JamMate 部署根地址；部署须有团队登录、Studio 和 MRT2 流式服务。运行 `python run_studio.py --out 新运行` 后在终端的隐藏输入处填写团队邀请片段。每次正式运行使用独立输出目录。

```bash
sha256sum -c 题库指纹.sha256
```
