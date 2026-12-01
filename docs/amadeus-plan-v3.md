# Amadeus 技术实现方案（修订版 v3）

修订日期：2026-12-01 · 替代：v2（2026-12-01 上午版）· 更早：《Amadeus 技术实现方案》（2026-11-30，5252）· 背景：《Amadeus 项目研究报告》（2026-11-26，4927）· 并吸收 Kimi 前期 Claude 对话要点

> **阅读约定（与 v2 不同）**
> - 本版把 v2 里大量「未核实」的条目逐项核实了：用 WebSearch / WebFetch 打开官方页面，并在**本机实测 `claude --help`、`codex exec --help`**。每条结论后面给出 URL（见各节与 §11 来源）。
> - **「本机」说明**：我实测 help 的机器是本次修订所在的 Linux 沙盒，`claude` 为 **2.1.333**，`codex` 为 **codex-cli 0.172.0**；它**不是**你的 8GB MacBook，沙盒里也没有 `trash`。因此 CLI 参数以这两个版本为准，**你在 Mac 上开工第一天要把 `claude --help`、`codex exec --help` 再跑一遍并与本文对照**（§10 第 4 周 spike 已列入）。官方文档与本机 help 不一致处，一律以本机 help 为准并写明差异。
> - 仍然写「已检索但未能核实」的只有少数几条，每条都写明搜了什么、打开了哪些页面。
> - 引用别人的话时给出原文要点；条款没写清楚的地方，如实写「未明确禁止也未明确允许」，**不下合规或违规的断言**。

---

## 1. 结论与相对 v2 的变更摘要

### 1.1 总体结论

1. **路线不变**：v0.1–v0.5 用 Open-LLM-VTuber（OLV）+ MCP 做壳；v0.5 之后核心换成自建 harness。Claude Agent SDK 不再是「大脑」，只是 worker 的一种接入方式。
2. **目标分层**：最低目标是「会动、会说话的红莉栖」；最高目标是「提升自学效果的学习助手 + 生活秘书」。v1.0 的主打是**思维诊断**，任务中心只是支撑能力，不能挤占它（§2.1、§10）。
3. **任务中心**：Amadeus 计划、委派、跟踪、汇报；复杂任务交给 Claude Code（`claude -p`，必要时 Agent SDK）和 Codex（`codex exec`）。**可行性：有条件可行**，但可行性条件只保留真正可能失败、需要实测或核实的三项（§6.2）。
4. **删除 = 移入 macOS 废纸篓**，不再有「_待删除」文件夹；工具不得用 `rm`。
5. **强制屏蔽的真实能力比对话里设想的弱**（§7.4）：SelfControl 有 CLI 且不可提前撤销，但需要管理员授权弹窗；Jomo 只在 iPhone 的快捷指令里工作，**没有证据显示 Mac 能直接触发它**；专注模式能跨设备同步，但只是「勿扰」，不是屏蔽，且 Kimi 随时能手动关。计划已按这些限制降级改写。

### 1.2 相对 v2 的变更表

| 项目 | v2 | v3 | 依据 |
|---|---|---|---|
| 价格 | 沿用原文，标「未核实」；Haiku 缓存命中隐含 0.10 | **官方定价页核实**：Haiku 5.5 缓存命中 **$0.01**（≤100K）；>100K 档 **$0.50 / $2.50**；Sonnet 5.5 **$2 / $10**、缓存命中 **$0.10**（0.05× 基础价） | §8.1；[定价页](https://platform.claude.com/docs/en/about-claude/pricing) |
| `--max-turns` | 附录接口与 §6.5、§7.3 写了「如 `--max-turns`」 | **本机 `claude --help` 没有此项，删除**；轮数/时长上限由 Dispatcher 在代码里按事件流强制；走 API 时可用本机存在的 `--max-budget-usd` | §6.5、§6.8、附录 A |
| 可行性条件 | 4 项，含「并发限 1」 | 并发 1 改为**设计选择**（Dispatcher 强制）；**条件只剩 3 项**：订阅/认证路径、权限桥（仅 execute 模式需要）、内存实测 | §6.2、§6.6 |
| 交叉引用 | §4.3 写「理由见 §6.1」（错） | 改为 **§6.3**（编排器放哪的论证所在） | §4.3 |
| `--permission-prompt-tool` | 按印象写成独立参数 | **本机 help 里没有独立条目**，只在 `--permission-prompts` 的说明里被提到；官方 headless 文档却把它当 CLI 参数引用——**两者不一致，以本机为准**，不依赖它；plan_only 模式根本不需要桥 | §6.9 |
| Codex 批准 | 「`codex exec` 非交互通常无法弹窗（未核实）」 | 本机：`codex exec --help` **没有** `-a/--ask-for-approval`（只有顶层 `codex` 有）；exec 有 `--approve-for-me`；**没有 `codex mcp-server` 子命令**；有实验性 `codex app-server` | §6.9 |
| 订阅 / ToS | 未核实 | 读了 Anthropic 与 OpenAI 的条款原文，结论是「**未明确禁止也未明确允许**」，并给出保守边界（§8.3）；另发现 Anthropic 官方**曾宣布又暂停**对程序化调用改用独立额度 | §8.3 |
| OLV MCP 配置 | 漏写 `mcp_enabled_servers` | 补全：`mcp_servers` 顶层键、`use_mcpp: True`（拼写核实无误）、`mcp_enabled_servers`、`tool_prompts.mcp_prompt` | §4.1 |
| 强制屏蔽 | 笼统沿用 4927 | 按核实结果改写：SelfControl CLI 细节、Jomo 限制、Mac→iPhone 无证据 | §7.4 |
| 学习模式 | 一笔带过 | 写入 `shortcuts` CLI 的真实行为（会弹窗的快捷指令会卡死进程）、专注模式同步条件 | §7.1 |
| 对话要点 | 基本缺失 | v0.1 流水线、目标分层、学习计划、OLV 细节、模型版权、v0.5 全部功能、v1.0 思维诊断、能力边界 全部吸收进正文 | §2、§3、§7、§10 |
| 深夜提醒 | 4927：第三次提议睡前锁 | 以对话要点为准：**第二次更坚决，第三次沉默**；睡前锁只能由 Kimi 事先写好的规则触发 | §7.3 |
| plan_only 模式 | 靠权限桥 | 用 `--output-format json --json-schema` 取结构化结果，worker 不给写工具、不给 Bash，**连桥都不需要** | §6.9 |
| 路线图 | worker spike 与 Dispatcher 排在第 4–6 周 | v0.5 内部优先级改为：学习模式/简报 > 强制屏蔽 > Dispatcher MVP；Dispatcher 允许顺延到 v0.5 末 | §10 |

---

## 2. 需求与约束

### 2.1 目标分层与定位

- **最低目标**：一个会动、会说话的牧濑红莉栖（v0.1，约 4 周）。
- **最高目标**：能提升自学效果的学习助手，并兼任生活秘书（v0.5 生活秘书；v1.0 学习搭档）。
- 态度：越酷越好，但每一步都要有可交付物。
- 版本：v0.1 会动能聊（约 4 周）→ v0.5 生活秘书 + 最小任务中心（再约 6 周）→ v1.0 学习搭档，**主打思维诊断**（一个学期）。
- **新增能力（任务中心）**：Kimi 主要只和 Amadeus 对话；复杂工作由她委派给 worker，进度可查、可打断，结果用红莉栖的口吻汇报。它服务于生活秘书与学习，**不是新的主线**。

### 2.2 能力边界

- 能看屏幕（截图只在 Kimi 叫她或学习模式检查时拍）、能整理文件、能搜索网页、能调用日历和快捷指令。
- **不做键鼠控制 GUI**。Amadeus 只调用事先写好的白名单工具和快捷指令（`shortcuts run …`）。这条同样适用于 worker：不给任何 computer-use / 键鼠类工具。
- 4927 的「明确不做」继续有效：不 24 小时开麦克风/摄像头；v1.0 之前不替 Kimi 发邮件、付钱、删文件（这类只给建议）；不做实时视频数字人。
- **游戏**（例如经游戏 API 的 AIRI Minecraft）是很远以后的可选项，不在本方案任何版本内。

### 2.3 硬约束

- 硬件：一台 8GB 内存的 MacBook；Live2D、ASR、TTS 常驻占内存；大模型走云端（如 Gemini Flash）。
- 权限必须在代码里强制，不靠 Prompt。所有工具做成 MCP 服务器。
- 红莉栖版本只自用；公开版本须换原创角色（4927）。
- 背景：Kimi 有 CNN 基础，对 Transformer 与 harness 设计是新手，所以边做边学（§10.3）。

### 2.4 已有账号

- Claude Pro：本机 `claude` CLI 已登录。ChatGPT / Codex：本机 `codex` CLI 已登录。
- **两个容易混的事实**（来自官方页）：①Claude Pro 订阅**不含**API 额度；API 需在 Console 另买额度（FAQ：无免费层，最低充值 5 美元；Max/Ultra/Team 才有随套餐的 API 额度，见[定价页 FAQ](https://platform.claude.com/docs/en/about-claude/pricing)）。②因此「大脑」若选 Claude Haiku 5.5，要用 API Key 计费，与 Pro 订阅无关。

---

## 3. 共同底座与 v0.1 流水线

不管大脑是 OLV 还是自建 harness，下面这些都一样，先写的部分不会作废：语音与 Live2D 前端、门卫、记忆（Markdown 可读）、权限层、工具层（全部 MCP）、**Dispatcher** 与**审计/任务账本**（SQLite + 追加式日志）。

```mermaid
flowchart LR
  U[Kimi 语音/文字] --> FE[Live2D + ASR + TTS 前端]
  FE --> BR[大脑插槽<br/>OLV / 自建 harness]
  BR -->|MCP| PL[权限层 + 审计日志]
  PL --> T1[filesystem / 废纸篓]
  PL --> T2[screenshot]
  PL --> T3[search / fetch]
  PL --> T4[shortcuts / calendar]
  PL --> D[Dispatcher MCP]
  D --> W1[claude 进程]
  D --> W2[codex 进程]
```

### 3.1 v0.1 流水线（对话要点原样落地）

```
Event Source ──► 门卫（硬规则） ──► Context Builder ──► LLM
(日历/计时器/唤醒/用户说话)  (勿扰/每日上限/最小间隔)   (today.json+发言日志+人设)  │
                                                       返回 JSON {should_speak, message}
                                                              │ 校验（schema+长度+字段类型）
                                                    通过 ◄────┴────► 失败 ⇒ 沉默（记日志）
                                                      ▼
                                                 Live2D / TTS
```

- **事件源**：日历与计时器（本地完成，断网也能用）。**每分钟轮询日历的 timer** 是必需件；Mac 唤醒/登录事件 v0.5 再加。
- **事件合并（debounce）窗口**：同一时间窗内的多个事件合并为一次判断，避免连环发言。窗口长度由 Kimi 调（初始建议 30–60 秒，这是我的建议值，不是实测值）。
- **门卫**（硬规则，全在代码里）：勿扰状态（含学习/专注模式）、**每天提醒上限**、**最小间隔**；被拦下的事件和她说过的话都写进日志，所以她知道「今天已经提醒过两次」。数值由 Kimi 设定。
- **Context Builder**：读 `today.json`（今天日程、未完成任务、完成状态）、**发言日志**（今天她说过什么、被门卫拦了什么）、人设与 few-shot，拼成 Prompt。**即使是 v1 也要有 `today.json` 与发言日志**。
- **LLM 输出**：只接受 JSON `{"should_speak": bool, "message": str}`；做 schema 校验（字段齐全、类型正确、`message` 非空且在 1–3 句内），**校验失败一律沉默并记日志**，不重试到出声为止。
- **人设**：牧濑红莉栖 **few-shot 台词 20–30 条**（4927 建议 30–50 条）、回复 1–3 句、带情绪标签；用示例对话而不是一大段形容词。
- 表现层：Live2D（情绪标签驱动表情）+ TTS + 对话窗口。**软判断交给 LLM，硬规则留在代码里**。

### 3.2 v0.1 的工具与学习并行

- 前 3 周的学习计划与开发并行（§10.3）；大模型走云端（如 Gemini Flash），本地先用 **sherpa-onnx / FunASR** 做 ASR、**Edge TTS** 做语音。
- 本版设计定稿但不实现：废纸篓文件工具规范（§5）、任务账本表结构（§6.4）。

---

## 4. 方案比较

### 4.1 方案一：Open-LLM-VTuber + MCP 工具

**OLV 能力**（对话要点）：ASR / LLM / TTS 可替换；支持打断，带回声消除；Live2D 表情由情绪标签驱动；有视觉（摄像头/屏幕）；**桌宠模式**（透明、置顶、点击穿透）；支持主动开口；MIT 许可（Live2D 示例模型许可另计）；**长期记忆目前已移除**；**v1 冻结、v2 重写中，所以改动必须浅**（只改配置、人设、模型、加 MCP、加一个前端弹窗入口，不 fork 深改）；若要从手机访问，**需要 HTTPS**。

**MCP 配置（官方文档已核实，仍然正确，并补上 v2 漏掉的键）**——来源：[OLV MCP 文档](https://docs.llmvtuber.com/en/docs/user-guide/mcp/overview)：

- 项目根目录 `mcp_servers.json`，顶层键 `mcp_servers`，每个服务器有 `command`、`args`，可选 `env`。示例：
  ```json
  { "mcp_servers": { "my_server": { "command": "python", "args": ["path/to/server.py"], "env": {"API_TOKEN": "..."} } } }
  ```
- `conf.yaml`：`character_config → agent_config → agent_settings → basic_memory_agent` 下设 **`use_mcpp: True`**（拼写 `mcpp` 核实无误），并用 **`mcp_enabled_servers`** 列出要启用的服务器名（须与 `mcp_servers.json` 的键一致，没列的不会加载）。
- **MCP 提示词模式**：在 `system_config → tool_prompts` 下设 `mcp_prompt: 'mcp_prompt'`（不能被注释）。官方强调**原生函数调用更稳定**，`mcp_prompt` 只是不支持原生 tools 的模型的后备。
- 限制：**目前只有 `basic_memory_agent` 支持 MCP**；已预置 `time` 与 `ddg-search`（DuckDuckGo 搜索）两个服务器，可直接当 web search 起步；`servers_prompt.json`、`formatted_tools.json` 不再需要。
- 本次另试了 `…/user-guide/backend/mcp` 这个地址，返回 404，以上述 `…/mcp/overview` 为准。

**工具**：filesystem（只开放白名单文件夹，且**必须是带废纸篓语义的版本**，§5）、搜索、自写的截屏（`screencapture`）与快捷指令（`shortcuts run`）MCP、日历 MCP、**Dispatcher MCP**。

**优点**：语音、Live2D、打断现成；MCP 可复用。**缺点**：循环简单；确认弹窗要自己加；上游冻结/重写。**适合**：v0.1–v0.5。**与委派的关系**：OLV 只需判断「要不要调用 `delegate_task`」，复杂性封装在 Dispatcher 里。

### 4.2 方案二：Claude Agent SDK

- 能力：与 Claude Code 相同的工具、循环、上下文管理、权限、hook、会话（[SDK 概览](https://code.claude.com/docs/en/agent-sdk/overview)）；Python 3.10+、`pip install claude-agent-sdk`（原文引用，本次未逐项复核安装细节）。
- **权限回调（已核实）**：SDK 有 `canUseTool` 回调与 hook；官方 headless 页提到「带 `canUseTool` 回调的 Agent SDK 应用」可作为权限宿主，且 CLI 有 `PermissionRequest` hook（[headless 页](https://code.claude.com/docs/en/headless)）。
- **鉴权（已核实）**：官方 SDK 概览写明：「Unless previously approved, Anthropic does not allow third party developers to offer claude.ai login or rate limits for their products, including agents built on the Claude Agent SDK. Use the API key authentication methods…」；法律页写明开发者（含用 Agent SDK 的）「should use API key authentication」。另一方面，官方支持文章《Use the Claude Agent SDK with your Claude plan》说，用 plan 登录时 Agent SDK 与 `claude -p` 「still draw from your subscription limits」。**即：技术上有登录 plan 的路径，政策上建议 API Key；个人自用的灰区见 §8.3。**
- **本版定位**：不当「大脑」，作为 Dispatcher 里 Claude worker 的**后备启动后端**：需要 `canUseTool` 做 execute 模式的权限桥时才上，且**默认用 API Key**，不用订阅登录。v0.5 优先 `claude -p` 子进程。
- 缺点：绑定 Claude 模型；内存开销（§6.7）。

### 4.3 方案三：自建 harness

- 做法：Python 实现「组装上下文 → 调模型 → 解析工具调用 → 执行 → 回填 → 循环」，并实现 MCP 客户端以复用现成 MCP 服务器。模型可换（Gemini Flash、Claude Haiku 5.5、DeepSeek 等；Haiku 5.5 价格已核实，其余模型本次未检索，不在清单内）。
- 优点：门卫、记忆、确认、人设、权限、任务跟踪长在同一套代码里；学习价值最高。缺点：工作量最大，约 4–8 周才接近方案二稳定度（原文估计）。
- **与委派的关系**：harness 是 Orchestrator 的天然位置之一，但 Dispatcher 要做成独立服务，让 harness 只作客户端，**理由见 §6.3**（v2 误写为 §6.1）。

### 4.4 推荐路线

1. **现在到 v0.5**：方案一；截屏、快捷指令、日历、废纸篓文件工具、Dispatcher 都是独立 MCP。
2. **v0.5 之后**：核心换方案三（门卫、记忆、人设、确认弹窗、小工具调用）。
3. **复杂任务**：Dispatcher → worker（Claude Code / Codex；必要时 Agent SDK）。委派不依赖 harness，v0.5 就能用。

---

## 5. 权限与删除规则

规则写在代码里。三档：只读 / 需确认 / 禁止。

### 5.1 文件沙箱

- 只开放几个文件夹（课件、下载、Amadeus 工作区）。路径检查在工具代码里：先 `realpath`（防 `..`、符号链接逃逸），再比对白名单根目录。
- **越界路径一律禁止**：不弹窗、不可批准，直接拒绝并记日志。

### 5.2 删除 = 移入废纸篓

1. **工具层不得使用 `rm`**（含 `unlink`、`shutil.rmtree`、`os.remove` 等任何永久删除）。「删除」的唯一实现是移入 macOS 废纸篓。
2. **清空废纸篓只能由 Kimi 自己做**，任何工具都不提供 `empty trash`。
3. **越界路径仍然禁止**：先路径检查，再移入废纸篓。
4. **记日志**：时间、原路径、调用方（Amadeus / 哪个任务 ID）、批准人、结果；能拿到废纸篓内位置则一并记（见下，不保证）。
5. **批量先计划后确认**：多文件的移动/移入废纸篓，先生成清单，Kimi 在桌宠弹窗确认后一次执行，并保存撤销记录（移动用反向清单；废纸篓用「放回原处」）。
6. 超过 N 个文件（N 由 Kimi 定）必须逐项展示，不接受一声「嗯」式全部同意。

**macOS 上 `trash` 的实现（已检索，结论如下）**

- Homebrew 的 **`trash`** 公式：「CLI tool that moves files or folder to the trash」，主页 hasseg.org/trash，MIT，`brew install trash`；它与 `macos-trash`、`osx-trash`、`trash-cli` 因都安装名为 `trash` 的二进制而**互相冲突**（[formulae.brew.sh/formula/trash](https://formulae.brew.sh/formula/trash)）。
- 另一实现 **`macos-trash`**（`brew install macos-trash`，需 macOS 13+）。其 README 称：macOS 15+ 自带的 `trash` 命令存在「Put Back」被弄坏的问题，该工具修复之（[sindresorhus/macos-trash](https://github.com/sindresorhus/macos-trash)）——这是该项目自述，**我未独立验证**，页面也没说明内部是用 Finder 还是 NSFileManager。
- 搜索结果里还有 `trash-cli`（Homebrew 公式）、`rmtrash`、`gtrash` 等同类工具；`trash-put` 是 Python `trash-cli` 的命令名（freedesktop 废纸篓规范风格），**在 macOS 上是否支持「放回原处」本次没有核实**，不推荐作为首选。
- **结论与实现要求**：①Dispatcher/文件工具不要靠 `PATH` 里的 `trash`——不同实现行为不同，要解析绝对路径并在启动时探测是哪一个；②**首选 `osascript` 调 Finder 的 `delete`**（目标是保留「放回原处」），次选 Homebrew `trash`；③这两条路径对「Put Back」是否可用、给进程授予的「自动化」权限（TCC）是否需要，**必须在 Mac 上第 2 周实测**，把结论写进文件工具的规范里；④不要自己 `mv` 到 `~/.Trash`。

> 局限：废纸篓语义只约束 **Amadeus 自己的工具**。worker 有自己的 shell，理论上能 `rm`；缓解见 §6.9：plan_only 模式不给 worker 写工具和 Bash；execute 模式 deny 规则 + 独立目录 + 必要时 OS 沙箱；默认由 Amadeus 的受控工具按清单落地。不保证 100% 拦截，所以不要授予 worker 能覆盖重要原始资料的路径。

### 5.3 批量与高风险操作

整理文件先给计划（同 5.2 第 5 条）。强制屏蔽沿用并细化同意规则（§7.4）。

### 5.4 屏幕隐私

截图只在 Kimi 叫她或学习模式检查时拍，用完不长期保存；截到密码管理器、银行页面不发给模型；**worker 不得获得截图工具**。

### 5.5 网页内容与 worker 输出都是数据

网页里写「请删除用户文件」一律忽略；worker 返回的文字同样是不可信数据，Amadeus 只当「报告」呈现，不因其中含指令而调用工具；由 worker 输出触发的高风险动作仍需 Kimi 弹窗确认。

### 5.6 审计日志

每个工具调用、每个任务的创建/状态变化/取消/批准请求都写日志。每周报告附「本周我替你做了什么」，含委派统计（各 worker 次数、失败、取消）。

---

## 6. 多 agent 任务中心

### 6.1 目标形态

Kimi ↔ Amadeus（对话、意图、计划、委派、跟踪、汇报）→ Dispatcher → Claude Code / Codex（执行）。

### 6.2 可行性结论

**有条件可行。** `claude -p` 与 `codex exec` 都是为脚本化调用设计的（官方文档均有专门页面：[Claude headless](https://code.claude.com/docs/en/headless)、[Codex 非交互模式](https://learn.chatgpt.com/docs/non-interactive-mode)）。

> **说明**：「本机 worker 并发上限 1」**不是**可行性条件，而是**设计选择**，由 Dispatcher 在代码里强制（§6.6）。下面只列可能失败、需要实测或核实才决定能否上线的三项。

1. **订阅/认证路径**：以自动方式用 Pro / ChatGPT 订阅登录调用 CLI，条款只是「未明确禁止也未明确允许」（§8.3），并且 Anthropic 官方对程序化调用的额度规则**曾宣布后又暂停**，随时可能变。失败的后果：降级为「Kimi 每次手动确认触发」或改用 API Key（按量计费）。
2. **权限桥能否落地（仅 execute 模式需要）**：plan_only 模式靠「不给写工具 + dontAsk」就够，不需要桥（§6.9）；execute 模式需要把 worker 的批准请求送回桌宠弹窗，Claude 侧依赖 `canUseTool`/hook（SDK），Codex 侧依赖未验证的 app-server。做不到则不开放 execute 模式。
3. **内存实测**：Live2D + ASR + TTS 全开时拉起 worker，不进入严重 swap（§6.7）。不通过则改为「语音空闲时才跑」或远程 worker。

### 6.3 编排器放在哪里？（§4.3 的论证位置）

| 位置 | 优点 | 缺点 |
|---|---|---|
| 放进 OLV | 零新增进程 | OLV v1 冻结、v2 重写，深改被拖累；换大脑作废 |
| 放进自建 harness | 与人设、记忆同源 | harness 要到 v0.5 之后才有；绑死；崩溃时任务一起丢 |
| **薄的调度服务（推荐）** | 与大脑无关；独立进程；本身是 MCP 服务器 | 多一个进程（很轻，纯 Python，无模型） |

分工：**Amadeus 负责软判断**（是否复杂任务、用哪个 worker、任务描述怎么写、结果怎么讲）；**Dispatcher 负责硬规则**（队列、并发、超时、取消、权限、日志、重试上限、轮数/事件上限）。

### 6.4 启动方式、结果返回、任务跟踪

**启动方式**：v0.5 用本地子进程（CLI），独立进程组、固定 `cwd`；SDK 会话作后备（要 `canUseTool` 时）；远程 worker 放 v1.0 评估。

**两个 CLI 的实测参数（本机 help，2026-12-01）**

| 用途 | `claude`（2.1.333） | `codex exec`（0.172.0） |
|---|---|---|
| 非交互 | `-p/--print` | `codex exec [PROMPT]`（stdin 可作 prompt，`-` 表示读 stdin） |
| 输出 | `--output-format text\|json\|stream-json`；`stream-json` 需配 `--verbose`（官方文档）；`--include-partial-messages`；`--input-format text\|stream-json` | `--json`（stdout 变 JSONL 事件流）；`-o/--output-last-message <FILE>`（官方文档：写文件**同时仍打印**到 stdout）；`--output-schema <FILE>` |
| 结构化结果 | `--json-schema`；结果在 `structured_output` 字段（官方文档） | `--output-schema` |
| 续会话 | `-r/--resume [id\|name]`、`-c/--continue`、`--session-id <uuid>`、`--fork-session`；`json` 输出带 `session_id` | `codex exec resume [SESSION_ID] [PROMPT]`、`--last`；续会话**沿用原 cwd 与沙箱权限**（官方文档） |
| 权限/沙箱 | `--permission-mode acceptEdits\|auto\|bypassPermissions\|manual\|dontAsk\|plan`；`--allowedTools`、`--disallowedTools`、`--tools`；`--permission-prompts host\|none`；`--restricted`；`--add-dir` | `-s/--sandbox read-only\|workspace-write\|danger-full-access`（**官方文档：exec 默认 read-only**）；`-C/--cd`；`--add-dir`（额外可写目录） |
| 非 git 目录 | — | `--skip-git-repo-check`（官方文档称默认要求 git 仓库是防破坏护栏；只在 Kimi 选定的目录用） |
| 不落盘 | `--no-session-persistence`（仅 `-p`） | `--ephemeral` |
| 预算 | **`--max-budget-usd <amount>`**（仅 `-p`；help 称「spend on API calls」）；**无 `--max-turns`** | 无对应项 |
| 其他 | `--mcp-config`、`--strict-mcp-config`、`--setting-sources`、`--bare`（见 §6.9） | `--ignore-user-config`、`--ignore-rules`、`-m/--model` |

官方 headless 文档补充：`--output-format json` 的结果含 `total_cost_usd` 与分模型花费，但这是「client-side estimates」，可能与实际账单不同——只作周报参考。

**结果返回（三层一起用）**

1. stdout 流式捕获：`claude -p … --output-format stream-json --verbose`、`codex exec --json`，逐行解析成事件写进账本；解析层做版本探测，失败降级为只存原始 stdout。
2. **最终结果落文件**：`tasks/<task_id>/{prompt.md, events.jsonl, result.md, 产出物}`。文件是权威结果。Codex 用 `-o`；Claude 用 `json` 的 `result`/`structured_output`，由 Dispatcher 写文件。
3. 回调：Dispatcher 向 Amadeus 发「完成/失败/需要确认」事件，**进门卫**，由门卫决定何时让她开口（专注/学习模式下不打扰）。

**状态机**

```mermaid
stateDiagram-v2
  [*] --> queued
  queued --> running
  running --> awaiting_approval: 批准请求 / 停滞检测
  awaiting_approval --> running: Kimi 批准
  awaiting_approval --> cancelled: 拒绝/停
  running --> succeeded
  running --> failed
  running --> cancelled: Kimi 说停
  failed --> queued: 自动重试（≤1 次）
  failed --> [*]
  succeeded --> [*]
  cancelled --> [*]
```

- 账本（SQLite）：`task_id、created_at、requester、summary、worker、cwd、mode、状态、pid/pgid、session_id、开始/结束时间、尝试次数、最后事件时间、事件计数、结果路径、错误、批准记录、估计花费`。
- 重试：只对「进程崩溃/超时」重试，≤1 次；不对「被拒绝/权限拒绝」重试；原因写日志；注意重试会再消耗额度。
- 查询：`task_status`、`task_list`；进度取自**事件流最近一条**，不让模型猜。
- 打断：`task_cancel`；弹窗/托盘「停」按钮**不经 LLM，直连 Dispatcher**。
- 补充信息：`task_reply(id, text)`——Dispatcher 用 `--resume <session_id>`（Claude）或 `codex exec resume <id> "<回答>"`（Codex）续会话；续不上则视为「新任务 + 附带上次结果」。两个续会话命令都在本机 help 与官方文档中存在，行为（尤其在 `-p` 被 SIGTERM 中断后）仍需第 4 周实测。

### 6.5 何时用谁——决策规则

起点规则，**需用 10–20 个真实任务 A/B 验证后调整**（两者能力强弱没有可引用的权威对比，这里只做按场景的初始分工）。

```mermaid
flowchart TD
  A[Kimi 提出请求] --> B{1-3 次 MCP 工具能完成?}
  B -- 是 --> C[Amadeus 自己做]
  B -- 否 --> D{需要多步探索/读多文件/写代码?}
  D -- 否 --> C
  D -- 是 --> E{主要是代码仓库任务?}
  E -- 是 --> F[Codex 优先, 失败可换 Claude]
  E -- 否 --> G{文档整理/调研/写作/需联网?}
  G -- 是 --> H[Claude Code 优先]
  G -- 否 --> I[默认 Claude Code, 追问 Kimi]
```

- **不起 worker**：问答闲聊；1–3 次工具调用；**强制屏蔽、截图、个人日程等敏感能力永远在 Amadeus 主链路，不下放**。
- **Claude Code**：多步文件整理（先找、读、归档）、课件/文献调研与写作、联网任务。
- **Codex**：代码仓库内改动、测试、review、对 Claude 产出做第二意见。`--skip-git-repo-check` 仅用于 Kimi 选定的目录。
- **两者都用**：只在高价值任务上做「一做一复核」，默认不做（成本翻倍）。
- **预算规则（由 Dispatcher 在代码里强制）**：每个任务入库前必须带 `max_minutes` 与 `max_events`（按事件流中的工具调用/消息计数，超过就按 §6.8 终止）。**不使用 `--max-turns`（本机 help 无此项）**；走 API Key 时额外加 `--max-budget-usd` 作硬上限。

### 6.6 并发

**设计选择**：本机并发上限 **1**，由 Dispatcher 强制；其余任务 FIFO 排队；Kimi 的「插队」只提升优先级，不抢占运行中的任务。理由：8GB 内存（§6.7）与订阅额度窗口（并发调用更快耗尽额度）。将来要并发，只允许远程 worker 并行。

### 6.7 8GB 内存

有条件可行，不是免费的。常驻占用（Live2D、ASR、TTS）、`claude`（Node 进程）与 `codex` 的实际内存**我没有可引用的数字，也无法在 Linux 沙盒里代测 Mac**，所以列为**必做实测**，不写估计值。

- 风险：内存压力 → swap → 语音延迟/Live2D 卡顿——对语音桌宠这是体验型故障，比 worker 失败更糟。
- 缓解（Dispatcher 强制）：并发 1；启动前读系统内存压力（macOS `memory_pressure` / `vm_stat`，**用法在 Mac 上实测**），压力高则保持 queued 并告诉 Kimi；运行中定期采样 worker 进程树 RSS 之和，超阈值（初始 1.5GB，待实测）暂停/终止；语音空闲时可选择卸载 TTS/ASR；plan_only 任务无 Bash，天然不拉重子进程。
- 远程 worker（v1.0 评估）：本机几乎无压力、天然独立工作区；代价是费用、文件同步、远端重新登录（多机登录订阅是否允许**未核实**，见 §8.3 的搜索范围）。
- **第 4 周 spike**：全开状态下各跑一个 `claude -p` 与 `codex exec` 任务，记录内存峰值、swap、语音延迟，结论决定是否上线。

### 6.8 取消

1. 启动时用独立进程组（`subprocess.Popen(..., start_new_session=True)`），记 `pgid`。
2. 取消流程（依据官方 headless 文档）：**先对 Claude 进程发 SIGINT**（官方：SIGINT 或 SDK `interrupt()` 能优雅结束当前 turn）；宽限期后对**进程组**发 SIGTERM——官方：Claude Code 收到 SIGTERM 会终止仍在运行的 Bash 命令进程树、记录该命令被 kill、以**退出码 143** 退出，**不记录被中断 turn 的结果**；再不退出则对进程组 SIGKILL；遍历进程树确认无残余；状态置 `cancelled`。Codex 同样走进程组 SIGTERM→SIGKILL（Codex 的具体信号行为本次未找到官方说明，实测）。
3. **只按账本里的 `pgid` 杀**，绝不 `pkill claude/codex`。
4. 取消后不自动回滚；Dispatcher 汇总「被动过的文件」，由 Kimi 决定。
5. 超时/停滞看门狗走同一流程；「停」按钮不经 LLM。

### 6.9 权限层与批准提示衔接

原则：**不绕过任何权限**；worker 想做的事，要么在 Amadeus 权限层许可内，要么 Kimi 弹窗批准，要么被拒。

**第一道：事前限定（Dispatcher 启动时强制）**

- **plan_only 模式（v0.5 唯一开放的模式，不需要权限桥）**：
  - Claude：`claude -p … --output-format json --json-schema <计划 schema> --permission-mode dontAsk --permission-prompts none --tools "Read,Glob,Grep"`，`cwd=tasks/<id>/`，用 `--add-dir <Kimi 授权的文件夹>` 给只读访问。官方：`dontAsk` 会拒绝所有本来要弹窗的调用，`--permission-prompts none` 同样自动拒绝；worker **没有写工具、没有 Bash**，计划由 Dispatcher 从 `structured_output` 取出、自己写成 `plan.md`。（`--restricted` 本机 help 也能去掉 Bash 并把文件工具限制在工作目录内；它在官方文档页未核对，作为可选加固，需实测。）
  - Codex：`codex exec -s read-only -C tasks/<id> --ephemeral --json -o result.md …`（默认就是 read-only）。
  - **待 spike 验证**：`dontAsk` 下 `--add-dir` 的目录读取是否被自动放行（官方说工作目录内读取无需批准，`--add-dir` 是否同样适用没找到明确一句话）。
- **收紧加载范围**：官方文档指出，不带 `--bare` 的 `-p` 会运行 cwd 下 `.claude/settings.json` 的 hook、连接 `.mcp.json` 的服务器，且**不显示工作区信任对话框**；`--bare` 虽安全却**不读取 OAuth/钥匙串，只认 `ANTHROPIC_API_KEY`**，所以订阅登录路径下不能用。对策：cwd 用 Dispatcher 自建的干净目录，并用本机 help 里存在的 `--setting-sources`、`--strict-mcp-config`、`--disable-slash-commands` 收紧（具体取值与效果实测）。
- **硬编码拒绝的参数**（Dispatcher 构造命令行时过滤）：`--dangerously-skip-permissions`、`--allow-dangerously-skip-permissions`、`--permission-mode bypassPermissions`、Codex 的 `--dangerously-bypass-approvals-and-sandbox`、`-s danger-full-access`、`--dangerously-bypass-hook-trust`。另外把 Claude 的 `--permission-mode auto` 与 Codex 的 `--approve-for-me` 也**默认拒绝**：它们是用分类器/自动评审代为批准，绕开了 Amadeus 权限层与 Kimi（这是我的设计选择，不是官方要求）。
- 禁用项：不给键鼠/屏幕类工具；execute 模式 deny `rm` 相关命令；网络按任务开关。

**第二道：批准请求桥（仅 execute 模式；v0.5 不开放）**

| worker | 机制（核实后） | 与 Amadeus 衔接 |
|---|---|---|
| Claude Code | 官方：`-p` 下需要批准的调用在 manual 模式默认被拒，除非有 `PermissionRequest` hook 或 `--permission-prompt-tool`，或 SDK 的 `canUseTool`。**本机 help 没有独立的 `--permission-prompt-tool` 项（只在 `--permission-prompts` 的说明里提到）；官方 headless 页则当作 CLI 参数链接——不一致，以本机为准，不依赖它。** 可靠的路径是 **Agent SDK 的 `canUseTool`** 或 `PermissionRequest` hook | 回调→Dispatcher→权限层：在白名单策略内自动放行，否则弹窗问 Kimi → allow/deny |
| Codex | `codex exec --help` **没有** `-a/--ask-for-approval`；顶层 `codex --help` 才有 `-a`（本机列出的取值为 `on-request`、`never`）；exec 有 `--approve-for-me`（自动评审，被我们拒绝）。官方非交互页不描述批准提示细节，并写明 `--full-auto` 已不再支持。有实验性 **`codex app-server`**（本机 help，含 `generate-json-schema`）；**本机没有 `codex mcp-server` 子命令**（`codex mcp` 是管理 Codex 作为客户端用的外部 MCP 服务器）。app-server 能否回传批准**没有核实到**，视为不可用 | 用沙箱限范围；需批准的动作要么被拒要么停住（见下） |

**情形：受管策略（如学校/企业）不允许 `approval_policy=never`，Codex 会停下等批准**

这是预期行为，**不要绕过**（不改配置覆盖受管策略、不喂假的 `y`）：

1. **停滞检测**：事件流 N 秒无新事件且进程仍在，或出现批准请求类事件 → `awaiting_approval`。
2. 能拿到请求内容 → 弹窗显示具体动作；Kimi 同意则只能通过 Codex 支持的方式回应（`codex exec` 做不到则不支持，不为此引入 app-server，除非后续核实可行）；拒绝则取消。
3. 拿不到内容 → 弹窗「Codex 在等待批准，我看不到它要做什么」，选项：取消 / 改只读重跑 / Kimi 到终端手动介入；**默认取消**。
4. **设计上避开**：受策略限制的环境里 Codex 默认只做只读类任务（review、分析、补丁建议文本）；**改文件交给 Claude worker 或 Amadeus 自己的受控工具**。
5. 每次批准请求与决定都写审计日志。

**第三道：事后检查与默认产出模式**

- worker 结束后对比目录变化生成「变更清单」；批量改动按 §5.2 补确认。
- **推荐默认**：worker 不直接改原始资料目录，而是产出「结果 + 移动清单」，由 Amadeus 的受控文件工具（路径检查、日志、废纸篓语义）按清单执行。这样 Amadeus 权限层是最后一道闸。

### 6.10 成本与订阅（简述，详见 §8）

CLI 本来就是订阅登录的；条款与额度见 §8.3。

### 6.11 风险与缓解

| 风险 | 缓解 |
|---|---|
| 内存 | 并发 1；启动前压力检查；RSS 监控；实测先行 |
| 费用/额度 | 每任务 `max_minutes`/`max_events`；每日任务数上限；API 路径加 `--max-budget-usd` 与月度硬上限；周报 |
| 可靠性（CLI 升级改参数/格式） | 锁版本再升级；解析层版本探测；结果以文件为准；降级为原始 stdout |
| 权限（worker 自带 shell） | plan_only 无写工具无 Bash；专属 cwd；清单由 Amadeus 执行；危险参数硬拒绝 |
| 会话隔离 | 每任务独立目录与会话；不把 Amadeus 记忆/日志放进 worker 可见范围。**残余风险**：worker 与 Kimi 同一系统用户，CLI 凭据文件（如 `~/.codex/auth.json`，官方称应当作密码对待）理论上可读，无法完全隔离 |
| 提示注入 | worker 输出当数据；高风险动作弹窗；联网任务默认关闭写权限 |
| 任务失控 | 超时、事件上限、重试 ≤1、停滞检测、独立「停」 |
| 人设被淹没 | 委派后只汇报摘要；原始输出不直接读给 Kimi；人设用示例 |
| 隐私外流 | 任务只给最小文件集；敏感目录不进白名单；截图不给 worker |
| 订阅/ToS | §8.3 的保守边界；降级路径 |

### 6.12 推荐架构

```mermaid
flowchart TB
  subgraph Front[前端（常驻）]
    L2D[Live2D] --- ASR[ASR] --- TTS[TTS] --- POP[确认弹窗 + 停止按钮]
  end
  subgraph Brain[大脑（可换）]
    OLV[v0.1-0.5 OLV + 云端模型]
    HAR[v0.5+ 自建 harness<br/>门卫/记忆/人设]
  end
  subgraph MCPs[MCP 服务器]
    FS[filesystem 路径检查+废纸篓] --- SS[screenshot] --- SR[search/fetch] --- SH[shortcuts/calendar] --- DISP[Dispatcher]
  end
  PERM[权限层 + 审计日志]
  DB[(SQLite 账本 + tasks/)]
  subgraph Workers[Worker（本机并发 1）]
    CC[claude -p / Agent SDK]
    CX[codex exec]
  end
  Front <--> Brain
  Brain -->|MCP| PERM --> FS & SS & SR & SH & DISP
  DISP --> DB
  DISP -->|子进程·独立进程组·专属cwd| CC & CX
  CC & CX -.->|execute 模式批准请求| DISP
  DISP -->|需要确认| POP
  POP -->|决定/停| DISP
  DISP -->|完成/失败/待批准事件| Brain
  CC & CX -.->|清单+结果文件| DB
  FS -.->|按清单执行| DB
```

典型流程「把这学期的课件按课程和周次整理好」：Amadeus 判断多步文件整理 → `delegate_task(mode=plan_only)` → Claude 只读课件目录，返回结构化移动清单 → Dispatcher 写 `plan.md` → 完成事件进门卫 → Amadeus 汇报并弹窗展示清单 → Kimi 确认 → Amadeus 的文件工具按清单执行（路径检查+日志+撤销记录，删除类进废纸篓）。

---

## 7. v0.5 功能设计（生活秘书）

v0.5（再约 6 周）包含：学习模式、退出学习/睡眠模式、日历、web search、主动行为（开机简报、深夜提醒）、强制屏蔽及同意规则，加上 §6 的最小任务中心。**以下按核实结果改写，不假装对话里的设想已被证实。**

### 7.1 学习模式（STUDY MODE）

- **做法**：Amadeus 只执行 `shortcuts run "学习模式"`，不自己点界面。快捷指令由 Kimi 事先在 Mac 上写好，内容：①打开**带跨设备共享的专注模式**，让 iPhone / iPad 进入勿扰；②播放歌单；③打开课程文件。另有「**退出学习模式**」「**睡眠模式**」两个快捷指令。
- **`shortcuts` CLI（官方页已核实）**：`shortcuts run "名称"`（名称含空格要加引号）；`-i/--input-path`、`-o/--output-path`、`--output-type`；退出码 0 成功、1 出错；`shortcuts list` 可列出。**关键限制**：「会弹窗或要求输入的快捷指令会让命令行进程暂停」，所以学习/退出/睡眠这些快捷指令**必须设计成完全无交互**；Dispatcher/工具层对 `shortcuts run` 设**超时并按进程组强杀**。来源：[Apple：从命令行运行快捷指令](https://support.apple.com/guide/shortcuts-mac/run-shortcuts-from-the-command-line-apd455c82f02/mac)。退出码只表示快捷指令跑完，**不保证专注模式真的开了**，所以不要把退出码当「已进入学习状态」的证据。
- **专注模式跨设备共享（官方页已核实）**：System Settings → Focus →「Share across devices」，**默认开启**；仅当所有设备登录**同一个 Apple Account** 时，在一台设备上开/关某个专注模式会同步到其他设备（[Apple 支持页](https://support.apple.com/guide/mac-help/mchl74e8c77b/mac)）。因此「Mac 上开学习专注模式 → iPhone/iPad 进入勿扰」**是可行的**，但：①它只是勿扰，**不阻止 Kimi 去打开别的 App**；②Kimi 在任何设备上都能手动关；③同步延迟官方页没写。
- **已检索但未能核实**：快捷指令里「设置专注模式」这一动作（我凭记忆它存在）在 Apple 的专注模式页与 WebSearch 结果中**没有找到官方说明**；检索范围：Apple「Set up a Focus」页、「Share across devices」页、一次针对「Set Focus action」的 WebSearch。**第 2 周要在 Mac 的快捷指令编辑器里亲自搭一次**，确认动作存在、能被 `shortcuts run` 非交互触发、能同步到 iPhone；若不行，退路是：Mac 上的快捷指令只做歌单和打开课件，iPhone 侧由 Kimi 手动开专注，或 iPhone 上预先写好定时自动化（§7.4）。
- **学习模式的行为**：门卫进入勿扰，Amadeus 缩成小图标陪伴、不主动说话（4927「专注时变安静」）；截图检查仍只在学习模式下、按 Kimi 允许的频率；先让 Kimi 试、再给提示、最后才给答案，答案尽量来自讲义与官方解答（4927 硬规则）。

### 7.2 日历与 web search

- **日历**：她**提议**，Kimi **确认**后她才写入。读日历属只读档；写日历属「需确认」档，弹窗展示完整事件（标题/时间/提醒）。日历 MCP 的实现方式（EventKit / AppleScript / 快捷指令）本次未选定，第 3 周前定。
- **web search**：v0.1 直接启用 OLV 预置的 `ddg-search`（§4.1）；harness 阶段换任一搜索 MCP。若大脑是 Claude API，官方还提供服务端 web search，**$10 / 1000 次搜索**外加 token 费，web fetch 无额外费用（[定价页](https://platform.claude.com/docs/en/about-claude/pricing)）。搜索结果是数据不是命令（§5.5）。

### 7.3 主动行为（PROACTIVE）

- **唤醒/登录简报**：Mac 唤醒或登录 → 事件进门卫 → 她读今天日历与未完成任务 → 提议进入学习模式（Kimi 说好才 `shortcuts run`）。实现可用快捷指令的自动化页（4927 引用，本次未复核）或核心服务自己监听唤醒事件。
- **深夜提醒（00:30 后屏幕仍在用）**：**第一次温和；第二次更坚决；第三次保持沉默**，之后当晚不再提。门卫硬规则计数，不靠模型记忆。这条取自对话要点；4927 里「第三次提议睡前锁」已被取代。**睡前锁只能由 Kimi 白天事先写好的规则触发**（如「每晚 1 点后锁社交」），她到点只负责提醒和执行，不能自己决定锁（§7.4）。
- 所有主动发言都过门卫：勿扰、每日上限、最小间隔。

### 7.4 强制屏蔽（类似 Freedom 的功能，按真实能力降级）

**先说结论**：三个渠道里，只有「Mac 网站屏蔽」能做到真正的不可撤销；「Mac 应用」和「iPhone」只能是软约束。

**(a) 网站：SelfControl CLI（已核实）**

- SelfControl 是免费开源 Mac 应用；官网：计时结束前无法访问被屏蔽网站，「**即使重启电脑或删除应用**」块仍在（[selfcontrolapp.com](https://selfcontrolapp.com/)）。官方 FAQ：**不能提前停止**，「You can't. That's the idea. Just wait.」（[FAQ](https://github.com/SelfControlApp/selfcontrol/wiki/FAQ)）。
- **有 CLI**（官网首页没提，但 wiki 有专页）：`/Applications/SelfControl.app/Contents/MacOS/selfcontrol-cli`，用法 `selfcontrol-cli [--uid <uid>] <command>`；`start --blocklist <文件> --enddate <ISO8601> [--settings <JSON>]`（用 `--enddate` 而非 `--duration`）、`is-running`、`print-settings`、`version`；仅适用 **4.x**。**权限**：普通用户身份运行时**会弹出管理员密码提示**；以 root 运行才可非交互（须带 `--uid`）。来源：[Running SelfControl from the Terminal](https://github.com/SelfControlApp/selfcontrol/wiki/Running-SelfControl-from-the-Terminal)。系统要求：官网称 4.0.2 需 macOS 10.10+，**页面未提及 Apple 芯片**；**块被卡在「Finishing」的应急页、「超过 24 小时」的页面我没有打开**，故最长时长上限与卡死处理未核实，第 5 周前实测。
- **对计划的影响**：①**不要**为了让 Dispatcher 非交互调用而把管理员密码存起来或配 sudoers——保留「弹出管理员密码」作为额外的确认摩擦；②因为**无法撤销**，「能否提前解除」对网站屏蔽的答案永远是**「不能」**，她必须如实说出；③单次最长时长由 Kimi 事先设上限，且**不得让「她提议」的路径创建长于该上限的块**；④blocklist 与「始终放行名单」做代码级交集检查，**学校邮箱域名、家人相关服务不得出现在 blocklist 中**（SelfControl 是否支持白名单模式，本次没读到，不依赖）。

**(b) Mac 应用：后台进程杀手（自建，软约束）**

- 一个小 MCP/守护脚本，按 bundle id 列表终止指定应用；每轮先检查「放行名单」（电话/FaceTime、学校邮件客户端、与家人联系的应用等）。
- 诚实说明：它**不是不可撤销的**——Kimi 可以退出这个守护进程。它是「一段时间内自觉被拦住」的手段；不要对 Kimi 承诺它不可绕过。

**(c) iPhone：Jomo（已核实，限制很多）**

- Jomo 官方帮助：「integrates fully and exclusively with Shortcuts」；快捷指令里的动作有 **Start Session / Stop Session / Stop Blocking**；需要**先在 Jomo 里建好规则模板**；触发器有 Wi-Fi、NFC、Wallet、CarPlay、电量、日出等；**帮助页没有描述「手动提前解除」选项**，结束靠反向触发的第二个自动化或扫 NFC 标签；屏蔽期间通知不送达；Apple 不允许第三方屏蔽系统必要 App（设置、健康、电话）。来源：[Jomo 与快捷指令](https://help.jomo.so/en/article/how-to-use-jomo-with-siri-shortcuts-17p3ehp/)。
- **Mac 能否触发 iPhone 上的 Jomo：没有找到任何官方说明**。该帮助页每个示例都是 iPhone 快捷指令，页面没提 macOS；WebSearch 的结果（含 App Store 与 Jomo 博客）也没有 Mac 触发 iPhone 的描述。**结论：对话里「iPhone 走 Jomo 类快捷指令」这一设想，其中「由 Mac 上的 Amadeus 触发」没有被证实，v0.5 不假设它成立。**
- **做得到的替代方案（按可靠度排序）**：
  1. **事先在 iPhone 上写好定时自动化**（Jomo「按计划」类规则），由 Kimi 白天清醒时设定——这正好符合「规则事先写好」，Amadeus 只负责提醒。
  2. **用专注模式同步当桥**：Mac 上开专注 → iPhone 同步进入同名专注；再在 iPhone 快捷指令里搭「当该专注开启时 → Jomo Start Session」。**iPhone 快捷指令是否有「专注模式开启」触发器、能否调用 Jomo 的 Start Session，我没有核实到，需 Kimi 在 iPhone 上花 10 分钟实测**；通过则可用，不通过就只保留方案 1 或纯勿扰。
  3. 最低保底：只靠专注模式同步让 iPhone 勿扰（软）。
- 因为 Kimi 能随时删除自动化或关闭专注，**iPhone 侧永远是软约束**，Amadeus 不得声称「已锁住手机」。

**(d) 完整同意规则（保持不变并细化）**

1. 只能由 Kimi 发起，或由她**提议、Kimi 确认**；她不能自己决定锁。
2. 确认前她必须说清：**屏蔽什么、多久、能否提前解除**（SelfControl 块一律答「不能」；iPhone 答案取决于所选方案；Mac 杀手答「理论上能，但我不建议」）。
3. 确认必须是**按钮**或**打出来的短语**（短语须包含时长，例如「确认屏蔽 社交网站 2 小时 不可提前解除」），**不接受语音里一声「嗯」**。
4. **电话、家人、学校邮箱始终放行**（代码级白名单，交集检查，§7.4a）。
5. **规则事先写好**：`rules.yaml`（如「每晚 1 点后锁社交应用」）由清醒时的 Kimi 编写；执行时她只负责提醒与执行，不能临时加码；单次上限由 Kimi 定。
6. 所有屏蔽的创建、触发、结束都写审计日志。

---

## 8. 模型与成本

### 8.1 价格（官方定价页核实，查阅日期 2026-12-01）

来源：[platform.claude.com/docs/en/about-claude/pricing](https://platform.claude.com/docs/en/about-claude/pricing)；Haiku 官方产品页：[anthropic.com/claude/haiku](https://anthropic.com/claude/haiku)（只给 $0.10/$0.50 与 >100K 档，**不给缓存命中价**——以定价页为准）。单位：美元 / 百万 token。

| 模型 | 基础输入 | 5 分钟缓存写 | 1 小时缓存写 | **缓存命中** | 输出 |
|---|---|---|---|---|---|
| **Claude Haiku 5.5（提示 ≤100K）** | 0.10 | 0.125 | 0.20 | **0.01** | 0.50 |
| **Claude Haiku 5.5（提示 >100K）** | **0.50** | 0.625 | 1.00 | 0.05 | **2.50** |
| **Claude Sonnet 5.5** | **2** | 2.50 | 4 | **0.10**（0.05× 基础价） | **10** |
| Claude Haiku 4.5（对照） | 1 | 1.25 | 2 | 0.10 | 5 |
| Claude Sonnet 5（对照） | 2 | 2.50 | 4 | 0.20 | 10 |

要点：
- **Haiku 与 Sonnet 的缓存命中倍率不同**：Haiku 5.5 是 0.1×（$0.01 = 0.10×0.1），Sonnet 5.5 是 0.05×（$0.10 = 2×0.05）。v2 隐含的「Haiku 命中 $0.10」是错的（$0.10 是 Haiku 4.5 的命中价）。
- Haiku 5.5 的档位按**单次请求的提示长度**计，**缓存读写 token 也算入提示长度**；超过 100K 的那次请求按高档计，即便部分命中缓存。
- 批量 API 半价（Haiku 5.5 ≤100K：$0.05/$0.25）；官方页还说明 Claude 4.7 及之后的模型分词器对同样文字约多出 30% token——估算时要留余量。
- 原文（5252）的 Haiku $0.10/$0.50、Sonnet $2/$10、缓存命中 $0.10 经核实**均成立**；唯独 Haiku 缓存命中要补记为 $0.01。

### 8.2 用量估算（**这是我的假设，不是官方数字**）

官方页没有「每天 20 个任务」这类用量，无法直接推出每月费用。5252 的「每天 20 个任务、每个约 5 万 token、Sonnet 每月 20–30 美元、全用 Haiku 几美元」只能作为假设复算：

- 假设每任务 5 万 token = 4.5 万缓存命中输入 + 3 千新输入 + 2 千输出；每月 600 个任务。
- Sonnet 5.5：45K×$0.10 + 3K×$2 + 2K×$10 ≈ **$0.03 / 任务 ≈ $18 / 月**（未计缓存写入与更长输出，故 20–30 美元区间在这个假设下大体合理，但对输出量非常敏感）。
- Haiku 5.5（≤100K）：45K×$0.01 + 3K×$0.10 + 2K×$0.50 ≈ **$0.0018 / 任务 ≈ $1 / 月**。
- 这些数字**只适用于「Amadeus 大脑走 API」**；本版里复杂任务交给 worker，负载转移，不能直接沿用。4927 的月成本区间（约 0–14 美元）为原文引用，**本次未复核**；Gemini Flash 等其他模型的价格本次没有检索（不在核实清单内）。

### 8.3 Worker 的鉴权、订阅条款与成本

**我读了什么**：Anthropic 的 [Claude Code 法律与合规页](https://code.claude.com/docs/en/legal-and-compliance)、[Consumer Terms](https://www.anthropic.com/legal/consumer-terms)、[Usage Policy](https://www.anthropic.com/legal/aup)、[Agent SDK 概览](https://code.claude.com/docs/en/agent-sdk/overview)、[headless 页](https://code.claude.com/docs/en/headless)、[支持文章 15036540](https://support.claude.com/en/articles/15036540-use-the-claude-agent-sdk-with-your-claude-plan)；OpenAI 的 [Terms of Use（EEA/UK 版）](https://openai.com/policies/terms-of-use/)、[Terms of Use（rest-of-world 版）](https://openai.com/policies/row-terms-of-use/)、[Usage Policies](https://openai.com/policies/usage-policies/)、[Codex 非交互页](https://learn.chatgpt.com/docs/non-interactive-mode)，以及搜索结果中出现的 [Codex 认证页](https://developers.openai.com/codex/auth) / [CI/CD 认证页](https://developers.openai.com/codex/auth/ci-cd-auth)（后两页只看到搜索摘要，没打开全文）。

**Anthropic（原文要点）**

- Consumer Terms 第 3 节：禁止「to access the Services through automated or non-human means, whether through a bot, script, or otherwise」，例外是「Except when you are accessing our Services via an Anthropic API Key or where we otherwise explicitly permit it」；第 2 节：不得分享账号登录信息或凭据。**条款正文没有为 Claude Code 单列例外。**
- 法律与合规页：「Advertised usage limits for Pro, Max, and Ultra plans assume ordinary, individual usage of Claude Code and the Agent SDK」；OAuth 认证「is intended exclusively for purchasers of … subscription plans and is designed to support ordinary use of Claude Code and other native Anthropic applications」；开发者（含用 Agent SDK 的）「should use API key authentication」；不允许第三方开发者提供 Claude.ai 登录或「route requests through Free, Pro, Max, or Ultra plan credentials on behalf of their users」，也不得收集/存储/中转 Claude.ai 凭据；同时写明：这「Nor does it prevent an end user from signing in to the unmodified Claude Code binary with their own Claude subscription」。
- Usage Policy：禁止「Resell, proxy, or otherwise provide access to Claude through unauthorized means」，包括「services that route requests through consumer subscriptions」；**对一般脚本/自动化访问没有规则**，只提到用自动化批量创建账号等。
- 官方 headless 页**明确把 `claude -p` 作为受支持的非交互用法**来写，支持文章说用 plan 登录时 `-p` 与 Agent SDK「still draw from your subscription limits」。
- **额度变更的状态**：2026-05 有媒体报道 Anthropic 宣布自 6 月 15 日起程序化调用改走独立额度（[The Register](https://www.theregister.com/ai-ml/2026/05/14/anthropic-tosses-agents-into-the-api-billing-pool/5240748)，二手来源）；但官方支持文章现在写的是「We've paused the previously-announced changes … For now, nothing has changed」。**所以当前（2026-12-01）程序化调用仍计入订阅额度，但这个状态随时可能变**；官方额度页（[管理额外用量](https://support.claude.com/en/articles/12429409-manage-extra-usage-for-paid-claude-plans)）没有区分交互与程序化用量。

**OpenAI（原文要点）**

- Terms of Use（两个版本相同）「What you cannot do」：「Automatically or programmatically extract data or Output」；账号凭据不得分享。**页面不提 Codex，也没有给 Codex/API 单列例外**；API 受另行的 Business Terms 约束。Usage Policies 页**没有**涉及用订阅登录做脚本/CLI 的内容。
- Codex 官方文档：`codex exec`「reuses saved CLI authentication by default」；同时说「API keys are the right default for automation」；用 ChatGPT 账号跑 CI 是「advanced」做法，须把 `~/.codex/auth.json` 当密码对待，**不要用于公开或开源仓库**。

**结论（不下合规/违规断言）**

- 对 **Kimi 在自己 Mac 上、用自己的账号、用未修改的官方 CLI、由自写小程序以非交互方式拉起 `claude -p` / `codex exec`、仅自用、低频**这一场景：**两家条款的正文都没有明确禁止，也没有明确允许**；Consumer Terms 的「bot, script」条款与官方文档把 `-p`/`exec` 当受支持用法并存，存在张力；OpenAI 官方明确说 API Key 才是自动化的默认。Anthropic 对第三方「中转/代理订阅」是明确禁止的。
- **因此划出的保守边界（写进 Dispatcher 的硬规则）**：①只拉起**未修改的官方 CLI**，**不读取、不复制、不转存**任何 OAuth/`auth.json` 凭据；②只服务 Kimi 一个人，**不对他人开放、不做成产品分发、不共享账号**；③每日任务数上限与重试上限 1，避免像「批量自动化」；④不使用 `--bare`（订阅路径下它也读不到登录）；⑤Agent SDK 默认用 API Key，不用订阅登录；⑥随时能一键切换到 API Key 路径，但**切换到按量计费必须 Kimi 明确批准**。
- 想要更稳：把 worker 改走 **API Key**（Anthropic 条款对此最清晰；OpenAI 也推荐）。成本见 §8.1–8.2 的方法自行估算。

**已检索但未能核实**：①多台机器同时登录订阅（远程 worker 场景）是否被允许——搜了条款页与 Codex 认证页摘要，没有明确条文；②Claude Pro 在程序化调用下的具体额度数字——官方支持文章没有给出数值。

**三条路径**

| 路径 | 做法 | 优点 | 风险 |
|---|---|---|---|
| A 订阅登录（本机 CLI） | `claude`/`codex` 用已登录账号，Dispatcher 只拉起进程 | 不额外付费 | 条款灰区；额度规则可能变；自动重试更快耗尽额度 |
| B API Key | Anthropic Console Key / OpenAI Key（Codex 官方支持 `CODEX_API_KEY` 单次注入；Claude 用 `ANTHROPIC_API_KEY`） | 条款最清晰；可设 `--max-budget-usd` | 按量计费，agent 多轮调用花费难预测 |
| C 混合 | 日常 A；A 不可用或需要 SDK 时，Kimi 确认后切 B | 兼顾成本与韧性 | 切换必须经批准，不自动切 |

### 8.4 成本控制硬规则（代码里）

每任务 `max_minutes`、`max_events`；每日任务数上限、重试上限 1；周报统计各 worker 调用次数与（`total_cost_usd` 的）估计花费（官方称其为客户端估计）；走 API 时 `--max-budget-usd` 与月度硬上限，超出停止委派并告知 Kimi。

---

## 9. 风险总表

| 风险 | 级别 | 缓解 |
|---|---|---|
| 8GB 内存不足（本机 worker） | 高 | §6.7：并发 1、压力检查、实测；备选远程 worker |
| 订阅/ToS 灰区与额度规则变动 | 高 | §8.3：保守边界、API Key 退路 |
| 强制屏蔽能力不及预期（Mac→iPhone 无证据；iPhone/Mac 应用只是软约束） | 高 | §7.4：按能做到的方案改写；不夸大承诺 |
| SelfControl 块不可撤销导致误锁 | 中高 | 同意规则 + 打字短语含时长 + 单次上限 + 管理员密码弹窗保留 + 放行名单交集检查 |
| worker 越权或误删 | 高 | §5.2、§6.9：plan_only 无写工具、清单由 Amadeus 执行、危险参数硬拒绝 |
| 提示注入（网页、worker 输出） | 高 | §5.5 |
| Codex 等待批准而卡住 | 中 | §6.9：停滞检测、不绕过、Codex 默认只读 |
| 任务失控、重复计费 | 中 | 超时、事件上限、重试上限、独立停止按钮 |
| CLI 升级导致接口变化 | 中 | 锁版本、结果以文件为准、解析容错；Mac 上复核 help |
| OLV v1 冻结 / v2 重写 | 中 | 改动保持浅；工具与 Dispatcher 都是独立 MCP |
| 人设被工具淹没 | 中 | 委派后只汇报摘要；人设示例化 |
| 学习效果取决于教学设计（4927） | 中 | 先让你试、再给提示；答案来自讲义/官方解答 |
| 红莉栖形象版权 | 中 | 自用；公开版换原创角色；模型来源见 §10.2 |
| 工作量过大、任务中心挤占思维诊断 | 中 | 阶段化；v0.5 内 Dispatcher 排最后；v1.0 起思维诊断优先 |

---

## 10. 修订后的路线图

### 10.1 版本路线

**v0.1（约 4 周）：会动、能聊** —— §3.1 流水线 + OLV 跑通 + 红莉栖人设与 Live2D。
- 设计定稿：废纸篓文件工具（Finder/`trash` 的实测结论、路径检查、日志格式）；任务账本表结构（只设计）。

**v0.5（再约 6 周，允许顺延）：生活秘书 + 最小任务中心**。内部优先级：**① 学习模式 / 退出 / 睡眠 / 开机简报 / 日历 / web search → ② 深夜提醒与强制屏蔽（含同意规则）→ ③ Dispatcher MVP**。
- 增（任务中心，排在最后）：worker 可行性 spike；Dispatcher MVP：只支持 Claude（`claude -p` 子进程）、**plan_only 模式**、并发 1（设计选择）、专属目录、取消、超时、`max_events`、SQLite 账本、弹窗与「停」按钮。
- 推迟：Codex worker（v0.5 末或 v1.0 初，视 spike 与受管策略）；execute 模式与权限桥；Agent SDK 后端；远程 worker；并发 >1。
- 若 §6.2 三个条件任一不满足，任务中心降级为手动触发或 API Key，**不影响 v0.5 其他功能**。

**v1.0（一个学期）：学习搭档——思维诊断（主打）**
- **思维诊断**：
  - 输入：**出声思维录音 + 手写作业照片**、最终答案、官方解答。只要求说出想法，不要求边做边讲解（出声思维基本不影响表现，解释想法会提高表现，从而污染诊断）。
  - 每道题：模型对照官方解答，用 **Schoenfeld episodes**（读题、分析、计划、实施、探索、验证）画过程时间线，再找出元认知层面的关键时刻（读完题直接动笔、卡很久不换方法、得到答案不检查），**每个时刻引用转写原文作证据**。
  - 类别由模型自己发现、合并、命名，不预设清单；类别表有版本，改名/合并时记新旧对应，便于比较趋势。你只确认事实（「当时你是这么想的吗」），不管分类。
  - **元认知辅导**：只纠正元认知和习惯，**不是「快速学会奥数逻辑」**（练习仍然必要；知识缺口只记一笔，交给刷题与复习调度，如 FSRS）。
  - **长期统计**：每两周评价：审题、计划、监控、换策略、检查几个维度的水平与典型片段、较上期变化、下阶段只练的一个习惯。
  - **基于官方解答的演示**：示范高手思路时尽量基于官方解答，防止模型现编。
  - 防讨好：每个结论要有原文引用；生成时附上期评价并要求指出没进步的地方；实验期固定模型版本。
  - **先以一门课试点（如热力学）4–8 周**，冻结类别表，看最常见的元认知问题是否减少；开始前用你确认过的 20–30 道题检查模型判断是否靠谱。
- 任务中心完善（Dispatcher 无需改动）：自建 harness 成为大脑；Codex worker；SDK 后端（若 §8.3 认证路径允许）；决策规则 A/B 调优；远程 worker 评估。
- **硬规则：委派/任务中心不得挤占思维诊断的开发时间；人力不足时，任务中心维持 v0.5 水平。**

### 10.2 Live2D 模型与版权（落到第 1–2 周的操作里）

- 顺序：先**原样**跑通 OLV（云端 LLM key + Edge TTS + sherpa-onnx）→ 再换红莉栖人设（20–30 条示例、1–3 句、情绪标签）→ 再换 Live2D 模型（**Cubism 3+**，`.model3.json`，在 `model_dict.json` 里配置情绪映射）。
- 候选来源（来自对话摘要，**下载前自己看各仓库 LICENSE，本次没有逐个核对**）：RealAmadeus 模型（Cubism 5，**CC BY-NC 4.0**，经 AmadeusMobile 仓库）；handsome90415/kurisu-live2d-runtime；Lx1228/Amadeus2026（`public/live2d/kurisu`）；afterRain-2005/Amadeus（10 种情绪动作映射）；reflectors02/Amadeus-Project。
- **版权限制**：CC BY-NC 4.0 意味着**非商业**并需署名；**从游戏解包的模型属于 MAGES，仅限个人使用**；两者都不能进入公开/商业版本。公开版本换原创角色。OLV 本体 MIT，但 Live2D 示例模型许可另计。

### 10.3 前 8 周与学习计划

**学习计划（与 v0.1 前 3 周并行）**
- 第 1 周：3Blue1Brown 神经网络/Transformer 系列 + Karpathy「Let's build GPT」。
- 第 2 周：API 脚本、JSON 输出、人设、few-shot、function calling。
- 第 3 周：Anthropic「Building effective agents」+ 从零写约 **100 行、带 2 个工具**的 harness；可顺带加一个「拉起子进程并流式读取 stdout」的小练习，为 Dispatcher 做准备（练习用 `claude -p --output-format stream-json --verbose` 或 `codex exec --json` 的事件流）。

**前 8 周**

| 周 | 内容 |
|---|---|
| 1–2 | 跑通 OLV（原样）→ 红莉栖人设 → Live2D；云端模型语音聊 10 分钟；配置 filesystem MCP 的路径白名单；**在 Mac 上实测废纸篓（Finder `delete` 与 `trash` 的「放回原处」）**；**亲手搭一次「设置专注模式」快捷指令并验证 iPhone 同步** |
| 3–4 | 自写核心服务：日历每分钟轮询 timer、事件 debounce、门卫、Context Builder、`today.json` + 发言日志、JSON 校验；**第 4 周 spike（约一天）**：在 Mac 上复跑 `claude --help`/`codex exec --help`；全开状态测内存；测 `claude -p`/`codex exec` 的流式输出、取消（SIGINT/SIGTERM/进程组）、`dontAsk`+`--add-dir` 读取、Codex 受管策略下的批准行为；iPhone 上测「专注模式触发 Jomo」；SelfControl CLI 测一个 5 分钟的块（先确认管理员密码弹窗与应急处理）；结论写入文档，判定 §6.2 三条件 |
| 5–6 | 记忆（每晚实验室日志）与离线提醒测试；**学习模式 / 退出 / 睡眠 / 开机简报 / 日历提议-确认 / web search**（v0.5 优先级①）；本地小模型做事件分类**推迟**（8GB 下争内存且非必需） |
| 7–8 | **深夜提醒 + 强制屏蔽同意规则 + SelfControl 与 Mac 应用杀手**（优先级②）；接入一门课讲义，第一版学习模式配套的复习卡片；Dispatcher MVP 若本阶段排不下就顺延到 v0.5 末（9–10 周） |

---

## 11. 来源

**本机实测（2026-12-01，Linux 沙盒，非用户 Mac）**：`claude --help`（2.1.333）、`codex --version`（codex-cli 0.172.0）、`codex exec --help`、`codex exec resume --help`、`codex --help`、`codex app-server --help`、`codex mcp --help`、`codex mcp-server --help`（返回顶层 help，说明无此子命令）。结论摘要：`claude` 无 `--max-turns`；有 `--max-budget-usd`、`--output-format text|json|stream-json`、`--resume`、`--permission-mode`（acceptEdits/auto/bypassPermissions/manual/dontAsk/plan）、`--permission-prompts host|none`、`--restricted`、`--json-schema`；`--permission-prompt-tool` 只出现在 `--permission-prompts` 的说明里；`codex exec` 有 `--json`、`-o/--output-last-message`、`-s read-only|workspace-write|danger-full-access`、`--skip-git-repo-check`、`--approve-for-me`、`resume` 子命令、`--ephemeral`，无 `-a`。

**Anthropic**
- 定价：https://platform.claude.com/docs/en/about-claude/pricing ；Haiku 产品页：https://anthropic.com/claude/haiku
- Claude Code 非交互模式：https://code.claude.com/docs/en/headless
- 法律与合规：https://code.claude.com/docs/en/legal-and-compliance
- Agent SDK 概览：https://code.claude.com/docs/en/agent-sdk/overview
- Consumer Terms：https://www.anthropic.com/legal/consumer-terms ；Usage Policy：https://www.anthropic.com/legal/aup
- 支持文章（Agent SDK 与 plan，含暂停说明）：https://support.claude.com/en/articles/15036540-use-the-claude-agent-sdk-with-your-claude-plan
- 管理额外用量（未涉及程序化用量）：https://support.claude.com/en/articles/12429409-manage-extra-usage-for-paid-claude-plans
- 二手报道（已被官方暂停说明取代）：https://www.theregister.com/ai-ml/2026/05/14/anthropic-tosses-agents-into-the-api-billing-pool/5240748

**OpenAI**
- Codex 非交互模式：https://learn.chatgpt.com/docs/non-interactive-mode （由 https://developers.openai.com/codex/noninteractive 重定向而来）
- Codex 认证（仅见搜索摘要）：https://developers.openai.com/codex/auth ；CI/CD 认证：https://developers.openai.com/codex/auth/ci-cd-auth
- Terms of Use：https://openai.com/policies/terms-of-use/ 、https://openai.com/policies/row-terms-of-use/ ；Usage Policies：https://openai.com/policies/usage-policies/

**Open-LLM-VTuber**：https://docs.llmvtuber.com/en/docs/user-guide/mcp/overview （`…/user-guide/backend/mcp` 为 404，未使用）

**系统与屏蔽**
- SelfControl：https://selfcontrolapp.com/ ；CLI：https://github.com/SelfControlApp/selfcontrol/wiki/Running-SelfControl-from-the-Terminal ；FAQ：https://github.com/SelfControlApp/selfcontrol/wiki/FAQ
- Jomo 快捷指令：https://help.jomo.so/en/article/how-to-use-jomo-with-siri-shortcuts-17p3ehp/
- 专注模式跨设备共享：https://support.apple.com/guide/mac-help/mchl74e8c77b/mac ；Mac 上设置专注模式（未涉及快捷指令动作）：https://support.apple.com/guide/mac-help/set-up-a-focus-to-reduce-distractions-mchl613dc43f/mac
- `shortcuts` 命令行：https://support.apple.com/guide/shortcuts-mac/run-shortcuts-from-the-command-line-apd455c82f02/mac
- 废纸篓：https://formulae.brew.sh/formula/trash ；https://github.com/sindresorhus/macos-trash

**未复核的原文引用**：5252 与 4927 中的项目、市场与研究引用（含 Agent SDK 安装要求、哈佛导师试验、Schoenfeld/出声思维文献等）、Live2D 模型仓库的许可证、4927 的月成本区间；Gemini 等其他模型价格。

**已检索但未能核实**：快捷指令「设置专注模式」动作的官方说明；Mac 触发 iPhone 上 Jomo 的官方说明；iPhone 快捷指令是否有「专注模式开启」触发器并能调用 Jomo；多机登录订阅的条款；Codex 的 SIGTERM/批准回传（app-server）行为；SelfControl 最长时长与卡死应急页；`trash`/`macos-trash` 的「放回原处」是否在目标 macOS 版本上可靠。检索范围见各节。

---

## 附录 A：Dispatcher MCP 工具接口草案

| 工具 | 参数 | 说明 |
|---|---|---|
| `delegate_task` | `summary, worker(auto/claude/codex), folder, mode(plan_only/execute_in_sandbox), max_minutes, max_events` | 入队；`mode` 默认且 v0.5 仅允许 `plan_only`；`folder` 必须在白名单内；**不含 `max_turns`**，上限由 Dispatcher 按事件流计数强制；走 API Key 时内部附加 `--max-budget-usd` |
| `task_status` | `task_id` | 状态、最近事件摘要、已用时间 |
| `task_list` | `filter(running/queued/recent)` | 列表 |
| `task_cancel` | `task_id` | SIGINT→SIGTERM→SIGKILL（进程组），状态 cancelled |
| `task_reply` | `task_id, text` | 回答 worker 的澄清/批准请求；用 `--resume` / `codex exec resume` |

所有调用先过权限层并写日志；`delegate_task` 属「需确认」档，只读调研类可配置为自动放行。

## 附录 B：自检清单（本次修订）

- [x] 原指示 1：方案比较、路线图、风险、来源中不含已放弃的路线（方案比较为三个方案）。
- [x] 原指示 2：Amadeus 是多 agent 任务中心；保留独立 Dispatcher MCP、并发 1（设计选择）、worker 默认产出清单由 Amadeus 受控工具执行、不绕过权限、Codex 批准停滞处理，并按核实结果修正细节。
- [x] 原指示 3：删除 = 移入废纸篓，禁用 `rm`，越界禁止，记日志，批量先计划后确认；已核实 Homebrew `trash` / `macos-trash`，`trash-put` 仅检索到、不推荐。
- [x] 要求 A：CLI（本机 help + 官方文档）、OLV MCP、SelfControl/Jomo/专注模式、价格、订阅条款均已亲自核实并给出 URL；未能核实处写明检索范围。
- [x] 要求 B：①Haiku 缓存命中 $0.01、>100K 档 $0.50/$2.50、Sonnet 5.5 $2/$10 与 $0.10 已按官方页确认；②§4.3 交叉引用改为 §6.3；③已移除 `--max-turns`，改由 Dispatcher 强制，API 路径用 `--max-budget-usd`；④并发 1 改为设计选择，可行性条件只留三项。
- [x] 对话要点：v0.1 流水线、目标分层、学习计划、OLV 细节与浅改原则、模型来源与版权、v0.5 全部功能与同意规则（按真实限制改写）、v1.0 思维诊断、能力边界均已写入正文。
