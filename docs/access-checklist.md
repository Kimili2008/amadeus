# Amadeus 开发准入清单：权限、账号、登录与密钥

日期：2026-12-01 · 依据：《Amadeus 技术实现方案（修订版 v3）》（下称 v3）与 `claude-chat-context.md`；对照 4927、5252
用途：给 Kimi 的开工清单——按 v3 开工前后，要准备哪些账号、登录、密钥和系统权限，每一项最小给到什么程度，以及在盒子上的 Claude Code 开着 `bypassPermissions` 的前提下怎么控制风险。

> **本文不含任何秘密值。** 盒子上的凭据只记录「有/无」和变量名或字段名，复核方法见 §5。
> **阶段标记**：`now` = 写代码前或第 1 周就要有；`v0.1` = 第 1–4 周内（含第 4 周 spike）；`v0.5` = 第 5–10 周；`v1.0` = 之后一个学期。
> **必需 / 可选**：「必需」= 没有它，v3 写明的对应功能做不出来；「可选」= 有了更方便或更稳，没有也能按计划推进。

---

## 1. 结论

### 1.1 盒子还是 Mac：**两台都要，Mac 是必需的，盒子是辅助**

- **Kimi 的 8GB MacBook 从第 1 周起就是必需的开发与运行场地。** v3 第 1–2 周要「跑通 OLV → 红莉栖人设 → Live2D → 用语音聊 10 分钟」，还要实测废纸篓和专注模式快捷指令。这些都依赖麦克风、扬声器、macOS 的 TCC 权限、`shortcuts`、Finder，**在 Linux 盒子上做不了**。
- **这台 Linux 盒子只适合做「与操作系统无关」的工作**：写和改计划、写纯 Python 逻辑和单元测试、用 `claude` / `codex` 做方案和代码审阅、整理和核对 Live2D 素材的许可证。盒子**不能**用来验收任何 Mac 专属功能。
- **两台之间的同步渠道**：建议用一个**私有 GitHub 仓库**（§2.A）。如果 Kimi 决定所有代码都只在 Mac 上写，盒子只用来出文档，那么 GitHub 就降为可选。

| 只在盒子上就能做 | 必须在 Mac 上做 |
|---|---|
| 修订 v3、写设计文档与规范（废纸篓工具规范、账本表结构） | 跑 OLV（ASR / TTS / LLM / 打断 / 回声消除）并实际语音对话 |
| 门卫、debounce、Context Builder、JSON schema 校验、`today.json` / 发言日志的纯逻辑和单测 | Live2D 桌宠模式（透明、置顶、点击穿透）与表情映射的效果验证 |
| Dispatcher 状态机、SQLite 账本、命令行构造与危险参数过滤（可以用假 worker 做单测） | 麦克风权限、Edge TTS 的实际播放、延迟体验 |
| 文件工具的路径检查（`realpath` 与白名单比对）逻辑与单测 | `osascript` → Finder `delete` 与 Homebrew `trash` 的「放回原处」实测（v3 §5.2） |
| 用 `claude -p` / `codex exec` 写方案、做 review；练习流式解析 `stream-json` / `--json` 事件流（v3 §10.3 第 3 周练习） | `shortcuts run`、专注模式与跨设备同步、iPhone 上的 Jomo 测试 |
| 下载 Live2D 候选模型并核对 LICENSE（只下载素材，不运行仓库里的脚本） | SelfControl CLI（要输入管理员密码）、Mac 应用杀手 |
| 人设台词与 few-shot 起草 | `screencapture` 截屏（屏幕录制权限）、系统日历的读写 |
| | 第 4 周 spike：在 Mac 上复跑 `claude --help` / `codex exec --help`，在功能全开的状态下测内存、取消和批准行为（v3 §6.7、§10.3） |
| | v1.0 思维诊断的录音与照片采集（录音必须在 Mac 或手机上进行） |

> 盒子有 XFCE 和 `scrot`，**技术上**也能跑 OLV 的网页界面，但它没有麦克风和扬声器，而且这样做就得把 LLM 的 key 放到盒子上。验证价值低、风险高，**不建议**。

### 1.2 现在（now）立刻要准备的最少集合

| # | 项目 | 放在哪 | 必需 / 可选 |
|---|---|---|---|
| 1 | **一个云端 LLM 的 API key**（按 v3 用 Gemini Flash，即 Google AI Studio / Gemini API key），并设好配额或预算上限 | **只放 Mac**（填进 OLV 配置） | **必需** |
| 2 | Mac 上的开发环境：Homebrew、Python（或 uv）、git；安装 Homebrew 时要输入一次管理员密码 | Mac | **必需** |
| 3 | Mac 的**麦克风权限**（第一次运行 OLV 时系统会弹窗，点允许） | Mac | **必需** |
| 4 | **新建私有 GitHub 仓库**，给盒子一个**只能访问这一个仓库**的凭据（首选 deploy key，次选 fine-grained PAT） | Kimi 的 GitHub 账号 → 盒子 | 推荐。只要盒子参与写代码就是必需的同步渠道 |
| 5 | 在盒子上设置 git 身份（`user.name`，邮箱用 GitHub 的 noreply 地址）。这不是秘密，但目前未设置 | 盒子 | 必需（前提是盒子要提交代码） |

**now 阶段不需要的**：Anthropic / OpenAI API key、搜索 key、ASR 或 TTS 的 key、Supabase、Full Disk Access、Accessibility、经典 PAT 或 `gh auth login` 的默认宽权限、Apple Developer 账号。理由见 §6。

### 1.3 `bypassPermissions` 下的总原则

盒子上的 Claude Code 默认以 `bypassPermissions` 运行，并且允许 WebSearch / WebFetch。所以：**凡是放到盒子上的东西，都要当作这个 Claude Code 能读、能用、在被提示注入时也可能外传。** 由此得出四条规则：

1. **盒子上只放「范围小、能吊销、泄露了也不心疼」的凭据**：单仓库的 deploy key 或 fine-grained PAT、有额度上限的实验 key。
2. **永远不放到盒子上**：Mac 的管理员密码、Apple Account、Kimi 主 GitHub 账号的完整登录（`gh auth login` 的默认 scope）、没设上限的计费 key、任何 Mac 端的 OAuth 凭据副本。
3. **Mac 上**：不要用 `bypassPermissions` 跑 Claude Code。**跑 Claude Code / Codex 的终端 App，不要拥有屏幕录制、自动化、文件夹访问等 TCC 权限**（§2.E 有具体做法）。Full Disk Access 一律不给。
4. **凭据不进仓库**：`.env`、`conf.yaml` 里的 key、`mcp_servers.json` 里的 `env` 值、`data/`（记忆、日志、截图、账本）都写进 `.gitignore`。仓库里只放带占位符的模板。

---

## 2. 分条清单

每条的格式：**用途 / 阶段 / 最小范围 / 必需或可选 / bypassPermissions 风险与缩小办法**。

### A. GitHub

#### A1. 新建私有仓库 `amadeus`（名字自定）
- **用途**：在盒子和 Mac 之间同步代码与文档；保留版本历史，让盒子上的改动可以回滚。
- **阶段**：now。
- **最小范围**：在 Kimi 个人账号下建一个 **Private** 仓库。仓库只放代码、人设模板、配置模板和文档；**不放** Live2D 模型文件（许可证限制，见 §2.F）、`data/`（记忆、日志、截图、任务账本都属于个人隐私）和任何 key。
- **必需或可选**：推荐。只要盒子要写代码就必需；如果全在 Mac 上写，就可选。
- **风险与缩小办法**：盒子上的 Claude 有可能 `git push --force` 冲掉历史，或者误把敏感文件提交上去。缩小办法：①Mac 上保留一份本地克隆，当作权威副本；②盒子只推 `box/*` 分支，由 Kimi 在 Mac 上 review 之后再合并到 `main`；③如果账号套餐支持私有仓库的分支保护或 ruleset，就禁止对 `main` 强推（私有仓库能否使用取决于 GitHub 套餐，本次未核实）；④第一次提交前先写好 `.gitignore`。

#### A2. 盒子上的仓库凭据（盒子上 `gh auth status` 目前显示**未登录**）
- **用途**：让盒子能 `git clone / pull / push` 这一个仓库。
- **阶段**：now（与 A1 同时准备）。
- **最小范围（按推荐顺序）**：
  1. **首选：deploy key（SSH）**。在盒子上生成一对专用 ed25519 密钥，把公钥加到**该仓库**的 Settings → Deploy keys，勾选「Allow write access」。它只能对这一个仓库做 git 操作，不能调用 GitHub API，也碰不到其他仓库。盒子目前 `~/.ssh` 是空的，没有冲突。
  2. **次选：fine-grained PAT**（适用于要在盒子上用 `gh` 开 PR 或 issue 的情况）。Repository access 选「Only select repositories → 这一个仓库」；权限给 **Contents: Read and write**，**Metadata: Read-only**（这是强制项）；只有要开 PR 时才加 **Pull requests: Read and write**。有效期设 30–90 天。用 `gh auth login --with-token` 导入，**不要**走 `gh auth login` 的网页流程（它默认申请的经典 scope 会覆盖账号下所有仓库）。
- **不需要的 scope**：经典 `repo`（会授权**所有**私有仓库，太宽）、`workflow`（v3 没有规划 GitHub Actions；以后真的要加 CI，再单独补这一项）、`read:org`（个人仓库用不到）、`admin:*`、`delete_repo`、`gist`，以及 Actions、Secrets、Administration 这类细粒度权限。
- **必需或可选**：盒子参与写代码时必需。
- **风险与缩小办法**：Claude 能读到私钥或 token，被提示注入后可能外传。缩小办法：范围限定为单仓库；PAT 设过期时间；项目结束或怀疑泄露时，在仓库 Settings 里删除 deploy key 或吊销 PAT；仓库里不放秘密，这样即使泄露，损失也只限于这个仓库的代码。
- **是否要把仓库「授权给盒子上的 Claude Code」**：**不需要**安装 Claude GitHub App，也不需要配置 `@claude` 的 Actions 集成。那一套是给 PR 里的云端审阅用的，还要在 Actions 里存 API key，超出了 v3 的需要。盒子上的 Claude Code 只要能在本地仓库目录里 `git` 操作就够了，凭据就是上面这一个。

#### A3. Kimi 的 Mac 上的 GitHub 凭据
- **用途**：Mac 本地 pull 和合并。
- **阶段**：now。
- **最小范围**：Kimi 自己日常用的方式就行（例如 SSH key 或 `gh` 登录）。
- **风险与缩小办法**：Mac 上如果也运行 Claude Code，它能用到 Kimi 的完整 GitHub 权限。缩小办法：Mac 上的 Claude Code 不开 `bypassPermissions`，`git push` 和 `gh` 命令保持需要确认。

### B. LLM、订阅登录与 API key

#### B1. 「大脑」用的云端模型 key（Gemini API key）
- **用途**：OLV 的 LLM（v0.1–v0.5），以及之后的自建 harness（v0.5 之后）。v1.0 的手写作业照片属于多模态输入，同一个 key 也能用（以官方文档为准）。v3 §3.2 与对话要点都定为「大模型走云端，例如 Gemini Flash」。
- **阶段**：**now**（v3 §10.2：「先原样跑通 OLV（云端 LLM key + Edge TTS + sherpa-onnx）」）。
- **最小范围**：在 Google AI Studio 里，为 Amadeus 单独建一个项目和 key。在 Google Cloud 控制台给这个 key 加 API 限制，只允许 Generative Language API，并设置配额或预算提醒。**免费层和付费层的数据使用条款不同**，会把截图或学习内容发给模型之前，要看一下当前条款（v3 没有核实 Gemini 的价格和条款，这里只提醒，不下结论）。OLV 里填写的具体配置键名以 OLV 文档为准。
- **必需或可选**：**必需**（至少要一个云端 LLM key）。如果改用 Claude Haiku 5.5 当大脑，就换成 Anthropic API key（见 B4），**Claude Pro 订阅不含 API 额度**（v3 §2.4）。
- **风险与缩小办法**：**默认只放 Mac。** 如果第 2 周想在盒子上练「API 脚本、JSON 输出、function calling」，**另建一个独立的、低配额的 key** 给盒子，练完就删，不要和 Mac 上那个共用。key 只写进 `.gitignore` 里的本地配置文件，不进仓库。

#### B2. Claude Pro（`claude` CLI）登录
- **盒子上**：已有。`/home/box/.config/claude-auth/token.env` 存在（权限 600），本次复核时文件里只看到变量名 `CLAUDE_CODE_OAUTH_TOKEN`（`CLAUDE_AUTH_CODE` 这次在该文件里没有找到，可能设在别处，不影响结论）；`claude` 2.1.333 可以非交互运行。盒子上用它写方案、做 review，不需要再做什么。
- **Kimi 的 Mac 上**：**需要单独登录**，在 Mac 上运行 `claude`，按提示用 Kimi 自己的 Pro 账号登录。**不要把盒子上的 token.env 复制到 Mac**，反过来也不要。v3 §8.3 的保守边界第 ① 条就是「不读取、不复制、不转存任何 OAuth 凭据」。
  - **用途**：①Kimi 在 Mac 上用 Claude Code 辅助开发（可选）；②第 4 周 spike 和 v0.5 Dispatcher 的 Claude worker（`claude -p`，路径 A）。
  - **阶段**：v0.1（最晚第 4 周 spike 之前）。
  - **最小范围**：订阅登录本身没有 scope 可选。范围靠 Dispatcher 的命令行来收：plan_only 模式下用 `--tools "Read,Glob,Grep"`、`--permission-mode dontAsk`，并硬性拒绝危险参数（v3 §6.9）。
  - **必需或可选**：spike 和 Dispatcher 需要它时必需；日常开发中可选。
  - **风险**：在盒子上，bypass 状态下的 Claude 能读到 token.env，被提示注入后可能外传订阅凭据。缩小办法：文件保持 600 权限、放在仓库以外；任何仓库的 `.gitignore` 都写上 `*.env` 和 `token.env`；怀疑泄露时到 claude.ai 的设置里退出所有会话并重新登录。在 Mac 上，worker 和 Kimi 是同一个系统用户，凭据理论上能被读到，这是 v3 §6.11 写明的残余风险，无法完全消除。

#### B3. ChatGPT / Codex（`codex` CLI）登录
- **盒子上**：已有。`/home/box/.codex/auth.json` 存在（权限 600），`auth_mode` 为 ChatGPT 登录，文件里的 `OPENAI_API_KEY` 字段为空（值没有读取，只判断了是否为空）；`codex-cli 0.172.0` 可以使用。
- **Kimi 的 Mac 上**：**需要单独登录**（`codex login`，用 ChatGPT 账号），不要复制 `auth.json`。OpenAI 的官方文档要求把这个文件当作密码对待。
  - **用途**：第 4 周 spike（测试受管策略下的批准行为）；Codex worker 推迟到 v0.5 末或 v1.0 初。
  - **阶段**：v0.1（spike），正式使用在 v0.5 末或 v1.0。
  - **最小范围**：Dispatcher 只用 `-s read-only`，并硬性拒绝 `danger-full-access`、`--dangerously-bypass-approvals-and-sandbox` 和 `--approve-for-me`。
  - **必需或可选**：v0.5 的 Dispatcher MVP 只用 Claude，所以 Codex 登录在 v0.5 之前**可选**。
  - **风险**：同 B2。如果 Kimi 的 ChatGPT 账号属于学校或企业工作区，可能有受管策略（v3 §6.9）。遇到这种情况不要绕过，Codex 只做只读任务。

#### B4. 路径 B（API key）需要的 key——**可选，推迟**
v3 §8.3 的路径 B 只在「订阅路径不可用、需要 Agent SDK、或 Kimi 明确批准改为按量计费」时才启用。届时需要：

| key | 用途 | 最早阶段 | 最小范围 | 风险与缩小办法 |
|---|---|---|---|---|
| `ANTHROPIC_API_KEY`（Anthropic Console） | Claude worker 的路径 B；Agent SDK 后端（v3 规定默认用 API key）；或者用 Haiku 5.5 当大脑 | v0.5 末 / v1.0（Agent SDK 后端在 v1.0） | 在 Console 里给 Amadeus 单独建一个 workspace，设**月度花费上限**；key 只给这一个用途；最低充值 5 美元（v3 §2.4）；Dispatcher 再加 `--max-budget-usd` | 只在 Mac 上、只注入给 worker 子进程的环境变量，不写进 shell 配置；不放到盒子上。如果盒子要做实验，另建一个额度极低的 key |
| `CODEX_API_KEY` / OpenAI API key | Codex worker 的路径 B（v3：Codex 支持用 `CODEX_API_KEY` 单次注入） | v1.0 | 单独建 OpenAI project，设预算上限；如果 key 支持权限限制，就只开需要的权限 | 同上 |

**现在不要注册或充值。**

### C. 搜索、ASR、TTS

| 项 | 用途 | 阶段 | 是否需要 key / 登录 | 最小范围与结论 | 必需或可选 | 风险 |
|---|---|---|---|---|---|---|
| **OLV 预置的 `ddg-search`**（DuckDuckGo） | web search（v3 §4.1、§7.2） | v0.1–v0.5 | **不需要 key** | **起步够用**。在 `mcp_enabled_servers` 里启用即可 | 必需（这是 web search 功能的载体） | 搜到的结果是数据，不是指令（v3 §5.5）；非官方接口，可能限流 |
| 其他搜索 API（Brave、Tavily 等，或者大脑走 Claude API 时用官方服务端 web search，$10 / 1000 次） | ddg 不稳定时，或换成 harness 之后 | v0.5 之后，视需要 | 需要 key | 等 ddg 真的不够用再申请；申请时设用量上限 | **可选，推迟** | key 只放 Mac |
| **sherpa-onnx / FunASR**（本地 ASR） | 语音识别 | now（v0.1 第 1 周） | **不需要 key**。模型从 GitHub Releases、ModelScope 或 Hugging Face 的公开仓库下载，一般**不需要登录**（个别模型如果要求登录，就换一个模型，不必为此申请 token） | 下载前看一眼模型的许可证 | 必需（ASR） | 无凭据风险；8GB 内存下选小模型 |
| **Edge TTS** | 语音合成 | now（v0.1 第 1 周） | **不需要 key** | 它调用的是微软的在线朗读服务（非官方用法），要联网，**要朗读的文字会发给微软** | 必需（TTS） | 隐私：不要让她朗读密码之类的内容；服务失效时换本地 TTS |
| v1.0 出声思维转写 | 思维诊断 | v1.0 | 先用本地 ASR，或者用 B1 的多模态模型；如果质量不够，再评估云端 ASR 的 key | — | 可选，推迟 | — |

### D. Supabase 或其他云后端：**v0.1–v1.0 都不需要**

- v3 的全部存储都在本地：SQLite 任务账本、追加式审计日志、Markdown 记忆、`today.json`、`tasks/<id>/` 结果文件、本机白名单文件夹。v3 正文没有出现任何云数据库、用户系统或云同步的需求。
- 看起来像要后端、其实不需要的几种场景：
  - **手机访问 OLV 需要 HTTPS**（对话要点）：v3 没有把它排进任何版本。以后真要做，优先考虑内网穿透或 VPN 类方案，不需要后端数据库。**推迟**。
  - **备份**：用 Time Machine 或本地加密备份即可。`data/` 里是记忆、日志和截图，属于隐私，**不要**推到 GitHub，也不要传到云数据库。
  - **远程 worker**（v3 §6.7，v1.0 再评估）：如果要做，需要的是一台远端机器和那上面的 CLI 登录（多机登录是否合规 v3 标为未核实），也不是 Supabase。
- **结论**：Supabase 和任何云后端都是「以后如果公开或商业化**可能**用」，**标为可选并推迟，现在不要注册**。注册了也只会多出一组要保管的密钥（service_role key 一旦落到盒子上，风险很大），对 v0.1–v1.0 没有任何收益。

### E. Mac 系统权限（TCC 等）

**先说一个关键机制**：macOS 通常把权限记在「负责的 App」名下，也就是启动这个进程的终端 App（Terminal、iTerm 等）或打包好的 App。如果在**同一个终端**里既跑 Amadeus 服务又跑 Claude Code / Codex，Claude Code 就会**继承**这个终端拿到的屏幕录制、自动化、文件夹访问权限。

> **做法**：**用一个专门的终端 App（或之后用 launchd 启动）只跑 Amadeus 服务**，权限只授给它；Claude Code / Codex **在另一个没有这些权限的终端 App 里跑**（Dispatcher 拉起的 worker 子进程同样会继承 Amadeus 进程拿到的权限，这是 v3 §5.4「worker 不得获得截图工具」以外的另一层残余风险，应当在第 4 周 spike 时确认 worker 是否能调用 `screencapture`）。权限具体记在哪个 App 名下，第 1–2 周实测后写进文档。

| 权限 | 对应功能（v3） | 最早阶段 | 授给谁 | 必需或可选 | 风险与缩小办法 |
|---|---|---|---|---|---|
| **麦克风** | OLV 的 ASR 语音输入 | **now**（第 1 周） | 运行 OLV 前端的浏览器或 OLV 桌宠 App | **必需** | 遵守「不 24 小时开麦」（4927），只在唤醒或按键时收音。不要给跑 Claude Code 的终端 |
| **屏幕录制**（Screen & System Audio Recording） | `screencapture` 截屏 MCP（Kimi 叫她看屏幕、学习模式检查）；OLV 的屏幕视觉 | **v0.5**（v0.1 不需要） | 只授给运行截屏 MCP 的专用终端或进程 | v0.5 必需 | **高风险**：截屏能拍到任何窗口。缩小办法：只授给 Amadeus 专用的终端；截屏工具只在用户触发或学习模式时可用（代码里强制），用完即删；worker 拿不到这个工具；**Claude Code 所在的终端绝不授予**。新版 macOS 会定期要求重新确认，这是正常现象 |
| **自动化（AppleEvents / `osascript`）→ Finder** | 废纸篓：`osascript` 调 Finder `delete`（v3 §5.2 的首选方案） | **v0.1**（第 2 周实测；文件工具在 v0.1 要能用） | Amadeus 专用终端 → Finder（每个目标 App 单独授权） | 视实测结果：如果 Homebrew `trash` 也能保留「放回原处」，就可以**完全不申请**这一项 | 控制 Finder 等于能动用户能动的任何文件。缩小办法：只授 Amadeus 专用终端 → Finder，不授「系统事件（System Events）」；工具代码里先做路径检查。**如果第 2 周实测发现 `trash` 工具能用，就优先用它，省掉这项授权** |
| **自动化 → 日历**，或**日历（Calendars）权限**（EventKit） | 每分钟轮询日历的 timer（v0.1 流水线）；她提议、Kimi 确认后写入日历（v0.5） | **读：v0.1 第 3–4 周**；写：v0.5 | Amadeus 核心服务或日历 MCP 的进程 | 读：v0.1 必需（也可以先用一份本地 `.ics` 或手写的 `today.json` 代替，把授权推迟到 v0.5）；写：v0.5 必需 | 日历含隐私。读写都走权限层；写入要弹窗确认（v3 §7.2）。实现方式（EventKit / AppleScript / 快捷指令）v3 要求第 3 周前选定，选完只授对应的那一项 |
| **快捷指令**（`shortcuts run`） | 学习模式、退出学习模式、睡眠模式（v3 §7.1） | **v0.5**（第 2 周先手动搭一次并测试） | 运行 `shortcuts` 本身不需要 TCC；快捷指令内部的动作（音乐、打开文件、专注模式）第一次运行时会在快捷指令 App 里询问 | v0.5 必需 | 快捷指令必须完全无交互，否则 CLI 会卡住；工具层设超时，按进程组终止。**不要**在快捷指令设置里打开「允许运行脚本」（v3 用不到），也**不要**在快捷指令里用界面脚本类动作（违反「不用键鼠控制界面」） |
| **专注模式**（Focus） | 学习模式通过快捷指令打开专注模式，并同步到 iPhone / iPad | **v0.5**（第 2 周测试同步） | 不给 Amadeus 任何权限：由快捷指令去设置；在系统设置 → 专注模式里打开「跨设备共享」；Mac 和 iPhone 要登录**同一个 Apple Account** | v0.5 必需（只是设置，不是授权） | 门卫判断勿扰时用**自己的状态**，不需要读取系统的专注状态，所以**不申请**「专注状态」权限 |
| **管理员密码**（SelfControl） | 网站强制屏蔽：`selfcontrol-cli start …` 会弹出管理员密码框（v3 §7.4a） | **v0.5**（第 4 周 spike 测一个 5 分钟的块；第 7–8 周正式接入） | 每次由 Kimi 本人在弹窗里输入 | v0.5 必需 | **不要**把密码存进任何文件、Keychain 条目或 sudoers，也**不要**用 root 守护进程实现无交互（v3 明确保留弹窗，作为额外的确认关口）。**绝对不能出现在盒子上** |
| 管理员密码（安装软件） | 安装 Homebrew、`trash`、SelfControl | now | Kimi 本人 | 必需（一次性） | 同上：只在本人面前输入，不交给任何 agent |
| **文件与文件夹**（「下载」「文稿」「桌面」等受保护文件夹） | filesystem MCP 的白名单文件夹（课件、下载、Amadeus 工作区） | **v0.1** | Amadeus 专用终端，**只勾选用到的那一个文件夹**（例如只勾「下载」） | 只有白名单里包含受保护文件夹时才需要 | **建议**：把 Amadeus 工作区和课件放在 `~/Amadeus/`、`~/Courses/` 这类非受保护目录下，这样**根本不需要 TCC 授权**；只有「下载」确实要整理时，才单独授权「下载」 |
| **完全磁盘访问权限（Full Disk Access）** | **没有任何功能需要** | — | **不授予** | **不需要** | 白名单文件夹的方案已经够用（v3 §5.1 本身就规定只开放几个文件夹）。授予 FDA 会让该终端里的任何进程（包括 Claude Code / Codex worker）读到邮件、信息、Safari 记录、其他 App 的数据和各类凭据，**与 v3 的最小权限原则直接冲突**。如果哪天某个工具报「没有权限」，应该先排查是不是路径不在白名单里，而不是去开 FDA |
| **辅助功能（Accessibility）** | **没有功能需要**：v3 §2.2 明确「不做键鼠控制界面」；桌宠的点击穿透属于窗口属性，不需要这个权限 | — | **不授予** | **不需要** | 一旦授予，就等于允许控制键鼠和读取界面，正是 v3 禁止的能力 |
| 输入监控（Input Monitoring） | 只在以后想加「全局按键说话」快捷键时才可能需要 | 推迟 | — | 可选 | 先用 OLV 自带的按键或界面里的按钮 |
| 摄像头 | OLV 的摄像头视觉；v1.0 手写作业照片也可以直接用手机拍照后导入文件，不必用摄像头 | 推迟 | — | 可选 | 默认不授予 |
| 登录项 / 后台运行 | v0.5 的开机简报：服务开机自启，监听唤醒事件 | v0.5 | 在系统设置的登录项里管理 | 可选（也可以手动启动） | — |
| 本地网络 | 只有在手机通过局域网访问 OLV 时才需要 | 推迟 | — | 可选 | — |

### F. Live2D 模型下载

- **从哪里获取**（来源是对话要点和 v3 §10.2，**下载前逐个核对 LICENSE，v3 没有逐个核对过**）：
  1. RealAmadeus 模型（Cubism 5，**CC BY-NC 4.0**，通过 AmadeusMobile 仓库获取）；
  2. `handsome90415/kurisu-live2d-runtime`；
  3. `Lx1228/Amadeus2026`（`public/live2d/kurisu`）；
  4. `afterRain-2005/Amadeus`（10 种情绪的动作映射）；
  5. `reflectors02/Amadeus-Project`。
- **是否需要登录**：都是 GitHub 公开仓库，`git clone` 或下载 ZIP **不需要登录，也不需要 token**。
- **阶段**：now / v0.1（第 1–2 周换模型）。要求 Cubism 3 及以上、`.model3.json`，并在 `model_dict.json` 里配情绪映射。
- **许可要点**：
  - **CC BY-NC 4.0**：必须署名，**不得商用**。
  - **从游戏解包的模型**：版权属于 MAGES，**只能个人自用**，不得再分发。
  - **仓库没有 LICENSE 文件**时，**默认是「保留所有权利」**，不能当作可以自由使用。这类仓库只作参考，或者联系作者。
  - 以上几种都**不能**进入公开或商业版本；公开版本要换成原创角色（4927）。
  - OLV 本身是 MIT 许可，但示例模型和 Live2D Cubism 运行库有各自的许可，公开分发前要再读一遍（本次没有核实）。
- **操作规则**：每个模型目录里放一个 `SOURCE.md`，写明来源 URL、commit、许可证名称和下载日期。模型文件**不提交**到 GitHub 仓库，就算是私有仓库也写进 `.gitignore`，避免以后仓库公开时连带公开。
- **bypassPermissions 风险**：在盒子上下载没有凭据风险，但这些仓库属于**不可信内容**。只取模型素材，**不要**在盒子上运行仓库里的脚本、`npm install` 或构建命令；每个仓库单独放进一个空目录。

### G. 其他账号

| 项 | 用途 | 阶段 | 必需或可选 | 说明 |
|---|---|---|---|---|
| Apple Account（Mac 和 iPhone 登录同一个） | 专注模式跨设备同步 | v0.5 | 必需（Kimi 应该已经有了） | **只在 Kimi 的设备上登录，不交给任何 agent** |
| iPhone 上的 Jomo | iPhone 侧的软屏蔽（v3 §7.4c：在 iPhone 上预先写好定时自动化） | v0.5 | 可选 | 是否收费、要不要订阅，本次没有核实；Mac 能否触发 Jomo 也没有证据 |
| SelfControl 4.x | 网站屏蔽 | v0.5 | 必需（如果要做网站屏蔽） | 免费，不需要账号 |
| Homebrew | 安装 `trash` 等工具 | now | 必需 | 不需要账号 |

---

## 3. 按阶段汇总

| 阶段 | 要准备的 |
|---|---|
| **now** | Gemini API key（只放 Mac，设配额）；Mac 开发环境和管理员密码（Kimi 本人输入）；麦克风权限；私有 GitHub 仓库 + 盒子用的单仓库 deploy key 或 fine-grained PAT；盒子的 git 身份；下载 Live2D 素材并核对 LICENSE；sherpa-onnx / FunASR 模型和 Edge TTS（都不需要 key） |
| **v0.1（第 1–4 周）** | 第 2 周：根据废纸篓实测结果，决定是否授予「自动化 → Finder」；白名单文件夹（尽量放在非受保护目录）；第 3–4 周：日历读取权限（也可以先用本地 `.ics` 推迟）；第 4 周 spike 前：**在 Mac 上单独登录 `claude`**（`codex` 可选）；第 4 周 spike 中用 SelfControl 试一个 5 分钟的块（手动输入管理员密码） |
| **v0.5** | 屏幕录制（只授给 Amadeus 专用终端）；日历写入；快捷指令里各个动作的授权；专注模式「跨设备共享」；SelfControl 正式接入；可选：Jomo、登录项；Codex 登录（v0.5 末） |
| **v1.0** | 可选：路径 B 的 Anthropic / OpenAI API key（设花费上限）；Agent SDK 后端用 API key；视转写质量决定要不要云端 ASR；远程 worker 再评估 |

---

## 4. 盒子上已具备 vs 仍缺

| 项 | 状态（2026-12-01 复核） | 是否要补 |
|---|---|---|
| `claude` CLI 登录（Pro，OAuth） | **有**。`token.env` 存在，权限 600，变量名 `CLAUDE_CODE_OAUTH_TOKEN`；版本 2.1.333 | 不用补 |
| `codex` CLI 登录（ChatGPT） | **有**。`~/.codex/auth.json` 存在，权限 600，`auth_mode` 为 ChatGPT，API key 字段为空；版本 0.172.0 | 不用补 |
| Claude Code 设置 | `defaultMode: bypassPermissions`，模型 opus；允许 WebSearch / WebFetch | 不用改；正因为是 bypass，盒子上的凭据才要保持最小 |
| GitHub | **无**：`gh` 已安装但未登录；`~/.ssh` 里没有密钥；没有 `GITHUB_TOKEN` / `GH_TOKEN` | **缺**：补一个单仓库的 deploy key（首选）或 fine-grained PAT |
| git 身份 | **无**（`user.name` 未设置） | **缺**：设置名字和 noreply 邮箱 |
| `ANTHROPIC_API_KEY`、`OPENAI_API_KEY`、`CODEX_API_KEY`、`GEMINI_API_KEY`、`GOOGLE_API_KEY` | **无** | **不用补**：盒子上不需要。如果要在盒子上做 API 练习，另建低额度的临时 key |
| `SUPABASE_*` | **无** | **不用补**（§2.D） |
| 工具 | git、node、python、uv、ffmpeg、jq、scrot；XFCE（`DISPLAY=:4`） | 不用补 |
| Mac 专属能力 | **不可能具备**：`shortcuts`、专注模式、SelfControl、`screencapture` 与 TCC、系统日历、Finder 废纸篓 | 只能在 Mac 上做 |

**Mac 上（Kimi 自己确认）仍缺或待确认的**：Gemini key；Homebrew / Python 环境；`claude` / `codex` 在 Mac 上的单独登录（v3 §2.4 写的「本机已登录」是在盒子上测的，**不能代表 Mac**）；麦克风授权；第 1 周起分开两个终端（Amadeus 专用 vs Claude Code 专用）。

---

## 5. 明确不需要或应当推迟的

| 项 | 结论 | 理由 |
|---|---|---|
| **Full Disk Access** | **不需要，不要申请** | 白名单文件夹就够；FDA 会让同一终端里的 Claude Code / worker 读到全盘隐私 |
| 辅助功能（Accessibility） | **不需要** | v3 禁止键鼠控制界面 |
| 经典 PAT 的 `repo` scope，或 `gh auth login` 网页流程的默认 scope | **不要用** | 会覆盖账号下所有仓库；用单仓库的 deploy key 或 fine-grained PAT 代替 |
| `workflow`、`read:org`、`admin:*`、`delete_repo`、`gist` | **不需要** | 没有规划 CI，也不涉及组织；以后要加 CI 时再单独补 `workflow` |
| Claude GitHub App / `@claude` Actions 集成 | **不需要** | 超出 v3 范围，还要在云端存 API key |
| Supabase / Firebase / 任何云数据库 | **推迟（可选）** | v0.1–v1.0 全部本地优先；只和以后的商业化有关 |
| Anthropic / OpenAI API key（路径 B） | **推迟（可选）** | 只在订阅路径失效、需要 Agent SDK、或 Kimi 批准按量计费时才启用 |
| 搜索 API key | **推迟（可选）** | `ddg-search` 起步够用 |
| ASR / TTS 的 key | **不需要** | sherpa-onnx / FunASR 在本地运行，Edge TTS 不需要 key |
| Hugging Face / ModelScope token | **不需要** | 公开模型不需要登录 |
| Apple Developer 账号 | **不需要** | 不签名、不上架；快捷指令和 CLI 都用不到 |
| 存储管理员密码 / 配 sudoers / 以 root 运行 SelfControl | **禁止** | v3 §7.4a 要保留密码弹窗，作为确认关口 |
| HTTPS 证书 / 域名 / 内网穿透账号 | **推迟** | 手机访问没有排进任何版本 |
| 把盒子上的 OAuth 凭据复制到 Mac（或者反过来） | **禁止** | v3 §8.3 的保守边界；Mac 上自己登录 |

---

## 6. 自检

- [x] **主题 1 GitHub**：建议新建私有仓库；盒子用单仓库的 deploy key（首选）或 fine-grained PAT（Contents 读写 + Metadata 只读，开 PR 时才加 Pull requests）；不需要 `repo`、`workflow`、`read:org`；不需要 Claude GitHub App；已记录盒子目前未登录。
- [x] **主题 2 LLM / 搜索 / ASR / TTS**：Gemini key 是 now 必需、只放 Mac；`claude` / `codex` 在盒子上已有，**Mac 上要单独登录，不复制凭据**；路径 B 的 `ANTHROPIC_API_KEY`、`CODEX_API_KEY` / OpenAI key 可选并推迟；`ddg-search` 起步够用；sherpa-onnx / FunASR 和 Edge TTS 都不需要 key。
- [x] **主题 3 后端**：v0.1–v1.0 不需要 Supabase 或任何云后端，标为可选并推迟。
- [x] **主题 4 Mac 权限**：麦克风、屏幕录制、自动化、日历、快捷指令、专注模式、管理员密码、文件夹、FDA、Accessibility 都给出了对应功能、最早阶段和结论；**FDA 和 Accessibility 明确不申请**。
- [x] **主题 5 Live2D**：列出 5 个来源；不需要登录；CC BY-NC 4.0 与 MAGES 仅限自用；下载前核对 LICENSE；模型文件不进仓库。
- [x] **主题 6 场地**：Mac 从第 1 周起必需，盒子只做和操作系统无关的工作；分工表已列出。
- [x] **没有泄露任何秘密**：全文只出现变量名、字段名、文件路径、文件权限（600）和「有/无」判断。复核时只用 `grep` 取变量名、`jq` 取键名，并判断 key 字段是否为空，没有输出任何值。已有的 v3、对话要点、4927、5252 等文件都没有修改。
