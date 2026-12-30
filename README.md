# EasyTrip · 轻量行程助手

> 一个**调用大模型 API、但每轮对话只花约 0.001 元**的旅游行程规划项目。
> 技术点全覆盖：大模型 API 调用、Agent 工具（function calling）、短记忆 / 持续记忆 / 长记忆画像、本地 RAG、前后端。
> 四人小组可直接分工，答辩现场零依赖也能跑。

---

## 1. 它解决什么问题

规划旅行的真实痛点是：**信息筛选、排期、算钱**是"计算活"，而大模型最贵、最容易出错的地方恰恰就是让它去干这些活（背景点、算门票、拼路线、写游记）。

EasyTrip 把分工彻底切开：

| 谁来做 | 做什么 | 成本 |
| --- | --- | --- |
| **本地 Python** | 景点筛选、按片区就近排序、分天分时段、闭馆校验、预算累加与超支替换、攻略检索 | 0 token |
| **大模型 API** | 听懂"两天、500 块、轻松点、想看清真建筑"，决定调哪个工具，把算好的结果整理成 150 字以内的结论 | 每轮约 0.001 元 |

所以它"必须调 API"，但一个月的演示额度也花不完一杯奶茶钱。

三条已经跑通的硬约束（答辩时容易被问到的点）：

- **1~7 天**：`tools.MAX_DAYS = 7`，"12.30号去杭州7天"会真的排满 7 天，景点池不够时按天均摊名额，不会出现"要 7 天只给 3 天"。
- **不认识的城市明确拒绝**：支持北京/南京/成都/杭州/石家庄/西安 6 城；问"去香港 3 天"会直接说没有该城市数据并给支持列表，**不会**拿历史里聊过的北京/杭州顶上（这一条同时放在意图解析和大模型调用之前，连一次 API 都不花）。
- **按天气推荐景点**：每天带天气预报（阿里云市场 `area-to-weather-date` 接口，AppCode 鉴权；没配 AppCode 时用本地季节常识兜底并标来源）。有雨的那天自动优先室内/博物馆，并把全城室内景点拉进候选池；爬山、自然类景点雨天降权。
- **人数与预算口径**：「预算 2500，2 个人」= 两人**合计** 2500，折算人均 1250 再除以天数；只有说「人均/每人」才按人均算，说「每天」才按单日算。不会再把 2500 当成每天 2500（那样 4 天就成了 1 万）。
- **点名第一站**：「第一天从天安门开始」「先去故宫」会把该景点钉进第 1 天第一站，并按它周边就近补当天其它景点。

---

## 2. 快速开始（3 步）

```powershell
# 1) 进入项目目录
cd D:\produce\1\EasyTrip

# 2) 一键启动（自动建虚拟环境、装依赖、起服务；配置直接读根目录 .env）
.\run.ps1
```

```powershell
# 3) 浏览器打开（零依赖演示页，由后端直接托管）
http://127.0.0.1:8000
```

同一局域网下的手机、平板或其他电脑，可使用本机局域网 IP 访问，例如：

```text
http://192.168.115.253:8000
```

`run.ps1` 已使用 `--host 0.0.0.0` 启动并打印局域网地址；首次开放时需允许 Windows 防火墙入站连接。若设备无法访问，确认所有设备在同一 WLAN，并检查路由器是否开启了“AP 隔离/客户端隔离”。

演示页首次打开会显示登录/注册卡片；管理员默认账号为 `admin / admin123`（可用 `.env` 的 `ADMIN_USERNAME`、`ADMIN_PASSWORD` 覆盖），普通用户必须注册后登录。登录成功后会进入一个全新对话，不会沿用上一账号的会话。进入工作台后仍可通过欢迎封面逻辑使用 `?cover=1` 重看封面、`?enter=1` 跳过封面。

**填 API Key（关键一步）**：把 `.env` 里的 `LLM_API_KEY` 换成你自己的 key，并让**地址、模型、key 三者属于同一个平台**（这是最常见的翻车点，见下面「配 API 的三件套」）。不填也能跑，只是会走**本地规则模式**，界面上会标出来。

### 配 API 的三件套：地址 + key + 模型要对得上

| 平台 | LLM_BASE_URL | 模型 ID 举例 |
| --- | --- | --- |
| 千问AI平台 / 百炼（新控制台，key 形如 `sk-ws-...`） | 控制台「按量付费 → OpenAI 兼容」那一栏，点复制，通常以 `/compatible-mode/v1` 结尾 | `qwen3.7-flash`、`qwen3.5-flash`（flash 档最便宜） |
| 百炼老地址 | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `qwen-turbo`、`qwen-flash` |
| DeepSeek | `https://api.deepseek.com/v1` | `deepseek-chat` |

**别猜，先自检**（不写数据库、不改配置，失败只退出）：

```powershell
.\.venv\Scripts\python.exe -m backend.check_api            # 查当前配置：列模型 + 跑一次最小对话 + 验证工具调用
.\.venv\Scripts\python.exe -m backend.check_api --list      # 只列出你这个账号真正在售的模型 ID
.\.venv\Scripts\python.exe -m backend.check_api --try-all   # 挨个试常见地址，看你的 key 认哪个平台
```

判断口诀：**401 = key 不属于这个地址；404 = 地址或模型 ID 不存在；429 = 限流/欠费**。地址复制不全时最先报的是 `getaddrinfo failed`（域名解析不了）。

首次填 key 后，建议这样验证一次真实调用：

```powershell
$login = Invoke-RestMethod -Uri 'http://127.0.0.1:8000/api/auth/login' -Method Post -ContentType 'application/json' `
  -Body '{"username":"admin","password":"admin123"}'
$headers = @{ Authorization = "Bearer $($login.token)" }
Invoke-RestMethod -Uri 'http://127.0.0.1:8000/api/chat' -Method Post -Headers $headers -ContentType 'application/json' `
  -Body '{"message":"南京玩两天，预算500，轻松一点","thread_id":"test"}'
# 返回里 mode 应该是 api，usage.cost 是这一轮的真实花费
```

---

## 3. 成本是怎么压下来的（可直接写进报告"系统优化"章节）

| 手段 | 具体做法 | 效果 |
| --- | --- | --- |
| 计算全部下沉本地 | 109 个景点、价格、时长、经纬度、开放时间、闭馆日都在 `backend/data/attractions.json`，筛选用 Python | 大模型不用背知识库 |
| 天气不额外问模型 | 天气由 `weather.py` 直接打接口（或本地规则），只把一句"有雨"塞进行程，不让模型去"分析天气" | 0 token |
| 天气结果缓存 6 小时 | 同一城市同一天只请求一次接口，进程内字典按 `(城市, 起始日)` 缓存 | 省接口配额（免费档 100 次/30 天） |
| 工具结果压成短文本 | `build_itinerary` 回给模型的是 5 行紧凑文本，不是完整 JSON | 单次工具结果约 200 token |
| 限制输出 | `MAX_OUTPUT_TOKENS=400`，提示词强制"不超过 150 字、禁止写景点介绍" | 输出 token 可控 |
| 首轮只让它决策 | 第一轮 `max_tokens=180`，模型只需要吐一个工具调用 | 省一半输出 |
| Embedding 不上云 | RAG 用字符 n-gram 哈希向量在本地算，0 依赖 0 费用 | 向量化不花钱 |
| RAG 节流 | 只取 top-3、每条截断 100 字、行程生成默认不带 RAG | 上下文短 |
| 记忆压缩 | 短记忆只留最近 3 轮；长记忆只留 5 条画像（预算/节奏/忌口/同行人/称呼） | 不重复喂历史 |
| 预算闸门 | `DAILY_TOKEN_BUDGET=60000`，超了直接停止调用并降级本地模式 | 不会半夜被刷爆 |
| 关掉思考模式 | `LLM_ENABLE_THINKING=false`，请求体带 `enable_thinking:false`。qwen3 系列默认先"想"再答，思考内容也算输出 token | 实测一句"收到"的输出从 255 token 掉到 26，耗时 4.4s → 1.3s |

**实测口径**（真实调用 qwen3.7-flash，界面截图 `docs/easy_trip_api.png`）：一轮完整对话 = 2 次模型调用（工具决策 + 结果整理），约 2.3k~2.6k 输入 + 200~400 输出 token，实测 **0.0003~0.0007 元/轮**；截图上 4 次调用累计 ¥0.0014。单价请按你自己模型的账单在 `.env` 里改 `PRICE_IN_PER_MTOK / PRICE_OUT_PER_MTOK`，界面上的花费是本地估算值（token 数是接口返回的真实值）。

---

## 4. 功能 ↔ 实习笔记考点对照

| 笔记考点 | 本项目落点 | 文件 |
| --- | --- | --- |
| 大模型 API 调用（OpenAI 兼容） | `httpx` 直连 `/chat/completions`，密钥走 `.env`，绝不硬编码 | `backend/app/llm.py` |
| Agent 工具调用 | 5 个工具的 function calling 循环，最多 2 轮（`search_attractions` / `build_itinerary` / `kb_search` / `get_weather` / `remember_preference`） | `backend/app/agent.py` |
| 第三方 API 接入（非大模型） | 阿里云市场天气接口，AppCode 鉴权、脏数据兼容解析、6 小时缓存、失败自动降级本地常识 | `backend/app/weather.py` |
| 天气驱动的推荐 | 雨天室内 +5 / 爬山自然 −4 / 散步拍照 −1.5；补齐景点时按"室内近、户外远"偏移；行程返回 `weather` 与 `warnings` | `tools.py` |
| 短记忆 | 进程内 dict + deque，只留最近 3 轮，重启即消失 | `backend/app/memory.py` |
| 持续记忆（持久化会话） | SQLite `messages` 表，重启后同一 thread 历史还在 | `backend/app/db.py` |
| 长记忆（用户画像） | `profiles` 表，按登录用户隔离，跨会话、跨 thread 生效 | `db.py` + `memory.extract_preferences` |
| 登录注册与权限隔离 | PBKDF2 密码哈希、Bearer Token、管理员/普通用户角色；管理员可看全局用量和所有用户记录，普通用户只能访问自己的数据 | `main.py`、`db.py`、`demo/index.html` |
| RAG 知识库 | 61 条攻略切片，本地向量检索，top-3 + 截断 | `backend/app/rag.py` |
| 本地业务工具 | 景点筛选、就近排序、分天排时、预算核算、闭馆替换 | `backend/app/tools.py` |
| 前后端交互 | FastAPI 提供鉴权、对话、历史、记忆、行程、用量等接口；Nuxt3 页面 + 零依赖演示页两套前端 | `backend/app/main.py`、`frontend/`、`demo/` |
| 成本控制 | 三道闸门 + 本地降级 | `config.py` / `llm.py` |

---

## 5. 目录结构

```
EasyTrip/
├─ run.ps1                      # 一键启动
├─ requirements.txt             # 只有 4 个依赖，装起来快
├─ .env                      # 本机配置与密钥（不提交；含管理员、API、天气等配置）
├─ backend/
│  ├─ app/
│  │  ├─ main.py                # FastAPI 入口 + 路由 + 静态演示页
│  │  ├─ config.py              # 配置与成本参数
│  │  ├─ llm.py                 # 大模型调用 + 计量 + 预算闸门
│  │  ├─ agent.py               # function calling 循环 + 工具分发
│  │  ├─ planner.py             # 对话主流程 + 规则兜底
│  │  ├─ tools.py               # 本地行程计算（核心业务代码）
│  │  ├─ memory.py              # 三级记忆
│  │  ├─ rag.py                 # 本地向量检索
│  │  └─ db.py                  # SQLite 持久层、用户/Token/权限查询
│  ├─ data/
│  │  ├─ attractions.json       # 109 个景点（6 城）
│  │  └─ kb/travel_tips.md      # 攻略知识库（61 条切片）
│  └─ tests/smoke_test.py       # 50 项端到端自测（含鉴权、权限隔离与 mock 大模型）
├─ frontend/                    # Nuxt3 前端工程（报告要求的那套）
└─ demo/index.html              # 零依赖演示页（截图、答辩都用它）
```

---

## 6. 接口清单

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| POST | `/api/auth/register` | 普通用户注册，成功后返回 Token |
| POST | `/api/auth/login` | 用户名密码登录，管理员/普通用户共用 |
| GET | `/api/auth/me` | 校验 Token 并返回当前用户与角色 |
| POST | `/api/auth/logout` | 注销当前 Token |
| GET | `/api/health` | 配置快照、景点数、RAG 切片数、支持城市（无需登录） |
| POST | `/api/chat` | 对话主接口，返回回复 + 结构化行程 + 工具调用记录 + 本轮花费 |
| GET | `/api/history?thread_id=` | 某会话的持久化历史；管理员可加 `scope=all` |
| GET | `/api/threads` | 当前用户会话列表；管理员可加 `scope=all` 查看全部用户 |
| GET | `/api/profiles` | 当前登录用户的长记忆画像 |
| POST/DELETE | `/api/profiles` `/api/profiles/{key}` | 手动维护画像 |
| POST | `/api/memory/clear?thread_id=` | 清空短记忆（演示"短期上下文失效"） |
| GET | `/api/attractions?city=` | 景点候选 |
| GET | `/api/kb/search?q=` | 攻略检索 |
| GET | `/api/weather?city=&days=&start=` | 按城市查天气（`source` 区分接口实况 `api` / 本地常识 `rule`） |
| GET | `/api/usage` | **仅管理员**：近 24h 全局 token 与花费；普通用户返回 403 |
| GET | `/api/plans` | 最近生成的行程；管理员可加 `scope=all` 查看所有用户 |

除注册、登录和健康检查外，业务接口都需要请求头 `Authorization: Bearer <token>`。用户身份由 Token 解析，不再信任请求体里的 `user_id`；普通用户传 `scope=all` 也不会提权。

`POST /api/chat` 请求体：

```json
{"message": "南京玩两天，预算500，轻松一点", "thread_id": "t1", "memory_mode": "persist"}
```

---

## 7. 三个记忆怎么演示

1. **短记忆**：同一 `thread_id` 连问两轮（"南京两天"→"预算再少点"），第二轮能接上；点"切换为仅短记忆" → "清空短记忆" → 再问"我刚才说了什么"，它会说没有上文。
2. **持续记忆**：随便聊两句 → 关掉后端（Ctrl+C）→ 重新 `.\run.ps1` → 同一个 `thread_id` 问"我们刚才聊到哪了"，历史仍在（来自 SQLite）。
3. **长记忆**：说"我叫李雷，学生，预算紧，怕累" → 点"开新会话"（`thread_id` 变了）→ 直接说"南京两天怎么排"，右侧画像里的预算/节奏会自动带上，不用重复说。

行程质量点也可以现场演示：输入"周一去南京"，它会提示中山陵/南京博物院周一闭馆并自动对调或替换；输入"预算 150 石家庄一天"，它会提示超支并给出压预算方案。

演示页底部几个 chip 就是按前几轮的 Bug 回放设计的，可以直接点：

| chip | 期望结果 |
| --- | --- |
| `12月30号去杭州7天` | 真出 7 天，且日期从 12-30 开始、跨年正确，行程卡带 7 条天气 |
| `去香港3天5000预算` | 明确回答"暂时没有香港数据"+ 支持城市列表，不返回北京/杭州行程，也不花一次 API |
| `西安3天，预算1200，想看兵马俑` | 正常生成西安 3 天行程，兵马俑排在首日核心景点，预算按单人总额折算 |
| `成都2天亲子，别太累` | 节奏按"轻松"排，每天 2 个点左右 |

多轮也可以连着问（`?q=第一句|第二句` 用竖线分隔，演示页会自动按顺序发送）：先说"12月31号去杭州3天，第一天去西湖，预算1800两个人"，再说"不，我想最后一天去西湖"——第二句不用说城市/天数/预算，会从上一句继承，西湖会挪到最后一天。

---

## 8. 自测

```powershell
.\.venv\Scripts\python.exe -m backend.tests.smoke_test
```

31 项全部通过（脚本内部已强制清空 `LLM_API_KEY`，不会真花钱），其中两项专门验证"真调 API"这条链路：

- **大模型 HTTP 调用 + 记账**：本地起一个 mock 的 OpenAI 兼容服务，真实走 HTTP，校验鉴权头、请求体、token 解析与费用入账；
- **function calling 链路**：mock 返回工具调用 → 执行 `build_itinerary` → 把工具结果回填 → 拿到最终回答。

其余用例覆盖：7 天排程、超过 7 天自动截断、"香港"不落回画像城市、`12.30号`/`12月30日`/`2027-01-05` 日期解析与跨年、天气兜底（无 AppCode 时 `source=rule`）、雨天优先室内（按 `tags` ∩ `{室内, 博物馆}` 计数）、人数与预算口径（2500/2 人 = 人均 1248，不是 10000）、点名第一站（D1 必须是天安门广场）、预算核算、多轮对话、三级记忆。

---

## 9. 四人分工建议

| 角色 | 负责 | 主要文件 |
| --- | --- | --- |
| A 后端 / API | FastAPI 路由、大模型封装、成本闸门、`check_api` 自检、部署 | `main.py`、`llm.py`、`config.py`、`check_api.py` |
| B 记忆与编排 | 三级记忆、画像抽取与合并、意图解析、Agent 循环与兜底 | `planner.py`、`memory.py`、`db.py`、`agent.py` |
| C 数据与算法 | 景点库、排程算法、预算裁剪、闭馆校验、RAG 知识库、天气联动 | `tools.py`、`rag.py`、`weather.py`、`data/` |
| D 前端与交付 | 演示页与 Nuxt3 页面、行程卡与天气条、用量面板、截图、文档 | `demo/`、`frontend/`、`docs/` |

接口边界已经切好（记忆、工具、检索各自独立），四个人改不同文件，合并冲突很小。**每人具体任务、验收标准、答辩话术、踩坑清单见 [`docs/四人分工.md`](docs/四人分工.md)。**

---

## 10. 常见问题

**Q：为什么用 SQLite 不是 PostgreSQL + pgvector？**
答辩现场不想因为数据库服务没起来而翻车。表结构和 SQL 都是标准写法（`db.py` 里只有 6 张表、无方言特性），要迁 PostgreSQL 时把 `sqlite3.connect` 换成 `psycopg` 连接、`AUTOINCREMENT` 改 `SERIAL` 即可；向量检索部分换成 pgvector 也只需替换 `rag.py` 的 `embed()`/`_cosine()`。报告里可以把它写成"为降低部署成本选择嵌入式库，接口层已做隔离"。

**Q：想换成 DeepSeek / 其它模型？**
改 `.env` 三行：`LLM_BASE_URL`、`LLM_MODEL`、`LLM_API_KEY`。只要兼容 OpenAI 的 `/chat/completions` 和 `tools` 参数就能直接跑。

**Q：控制台给的 Base URL 本机解析不了（`getaddrinfo failed`）怎么办？**
常见两种情况：① 从控制台复制时被截断（中间那串 `...` 不是真地址）；② 该域名当前网络不可达。实测同账号的 key 在 `https://dashscope.aliyuncs.com/compatible-mode/v1` 上一样可用（百炼与新版控制台同一套后端），跑一次 `check_api --try-all` 它会把能用的地址直接试出来，然后填进 `.env` 即可。

**Q：明明配了 key，界面还是显示本地规则？**
三个检查点：① `.env` 里的 key 有没有被编辑器**换行截断**（长 key 折成两行就只剩前半截，表现为 401）；② 改完 `.env` 有没有**重启服务**（配置是启动时读的）；③ 跑 `check_api` 看是不是 401/404。界面上角徽章写"未配置 API Key"就是 key 读成空，写"大模型 API 已就绪"才成立了。

**Q：模型 ID 到底填哪个？qwen-turbo 报 404 怎么办？**
模型名是跟着**平台**走的：百炼老地址（`dashscope.aliyuncs.com`）用 `qwen-turbo`；新控制台（key 形如 `sk-ws-...`、Base URL 在「按量付费 → OpenAI 兼容」里复制）一般只有 flash 系列，填 `qwen-turbo` 会 404。别猜——跑 `.\.venv\Scripts\python.exe -m backend.check_api --list`，它会把你账号下真正在售的 ID 打出来，并提示你配的那个在不在列表里；`--try-all` 可以判断这把 key 属于哪个平台。省钱选 flash 档即可，本项目单轮 2.2k~2.5k token，flash 价格下每轮仍在千分之几元。

**Q：额度用完了会怎样？**
`/api/chat` 不会报错崩掉：抛 `LLMUnavailable` → 自动切本地规则模式，回复里能看到原因，界面上标"本地规则"。这就是 `ALLOW_RULE_FALLBACK=true` 的作用。

**Q：端口 8000 被占用？**
`.\run.ps1` 里改 `--port 8001`，同时把 `demo/index.html` 里的 `API` 常量（用 `file://` 打开时才需要）和 `frontend/nuxt.config.ts` 的 `apiBase` 一起改。

**Q：Nuxt3 前端怎么跑？**

```powershell
cd frontend
npm install
npm run dev     # http://127.0.0.1:3000
```

后端要先起着。演示页（`demo/index.html`）不需要 npm，答辩时更稳，建议两个都留着：Nuxt3 写进报告，演示页用来截图。

**Q：天气接口怎么真正接上（不是本地常识）？**
去阿里云市场买"天气预报查询"这类 `area-to-weather-date` 接口（有免费试用额度），在控制台复制 **AppCode**（不是 AccessKey），填进 `.env` 的 `WEATHER_APPCODE=`，重启服务。`/api/health` 里 `weather_source` 会从 `rule` 变 `api`，`/api/weather` 返回的每条 `source` 也会变 `api`。没配也能跑：`weather.py` 用"城市南北 + 月份"的季节常识兜底，界面上天气条会标"季节性常识"而不是冒充实时预报。

**Q：为什么问香港却回了北京行程？**
早期版本的意图解析在判断"城市支不支持"之前先从历史/画像补城市，于是同一会话聊过北京后问香港，就被补成了北京。现在顺序反过来：先看这句话里有没有不支持的城市 → 有就直接拒答（并在 `handle_chat` 里前置短路，连大模型调用都跳过）。对应自测用例叫"不支持的城市不落回画像"。

**Q：要 7 天却只排 3 天？**
`days` 以前被硬编码上限（还有一版把景点池截在 `need*2`），导致景点不够就直接少排几天。现在 `MAX_DAYS=7`，并且景点池不够时会按天均摊名额（`divmod(total_slots, days)`），宁可某些天只排 2 个，也不会少给你一天。

**Q：预算被算成了好几倍（比如 2500 变 10000）？**
早期只认"人均日预算"这一个参数，模型把"预算 2500"直接塞进日预算，4 天乘出 10000。现在参数分成三种口径：`total_budget`（全团总额）、`per_person_budget`（人均总额）、`daily_budget`（人均单日），再配合 `people` 折算成人均日预算。更关键的是加了一层**确定性复核**：`handle_chat` 会用本地规则重新解析原话里的人数和预算，和模型传参不一致就本地重排一遍（不额外调模型）。所以模型传错也不会算错。

**Q：说"第一天从天安门开始"没反应？**
之前没有"点名景点"这个概念，纯按分数排序。现在 `parse_intent` 会抽 `start_with`（`从X开始` / `先去X` / `第一站X`），`build_itinerary` 把它钉进第 1 天第一项，并用距离加分让它周边景点优先补齐（所以 D1 会是"天安门广场 → 国家博物馆 → 故宫"这种能走通的顺序，而不是"天安门 → 香山"）。

**Q：多轮里说了"预算1800两个人"，下一句问就变成"未设预算"？**
两个原因都修了：① 意图解析现在会**从上一句和长记忆画像里继承**城市/天数/人数/预算，第二句只说"最后一天去西湖"也能接住三天两晚 1800 元；② 之前拿历史文本继承预算时把助手自己的回复也读进去了（回复里有"人均 900 元"），导致口径被判成"人均"、总额翻倍——现在只用**用户说过的话**做继承。另外加了回复金额守卫：模型写的"人均 X 元"和真实排程差超过 15% 就用本地模板重写。

**Q：问邯郸/乌鲁木齐为什么不支持，却回了杭州？**
原来"不支持城市"只有 50 来个常见城市，名单外的（比如邯郸）既不支持也没被拒，就被历史里的杭州顶上了。现在不支持名单扩到 300+（全国地级市 + 港澳台 + 常见境外），并加了两条兜底：① `去XX` 里的 XX 既不是支持城市、也不是某个景点名 → 直接拒；② 命中景点名（中山陵/北海公园里的"中山/北海"）不算城市。反过来，"我想去中山陵"这种只说景点的，会按景点库反推城市（→ 南京）。

**Q：刷新页面 / 开新会话后，记忆面板不动、对话也接不上？**
演示页原来每次刷新都重新生成 `thread`，历史自然丢了，面板也不会重拉画像。现在 `thread` 存在 `localStorage`，刷新后回放 `/api/history` 最近 10 条；`refresh()` 在没拿到随消息返回的画像时也会单独拉 `/api/profiles`，面板不会停在旧对话。点"开新会话"才会换 thread（这时候面板保留画像、短记忆清零，正是要演示的效果）。

**Q：数据是真的吗？**景点、价格、开放时间是**人工整理的参考数据**（2024–2025 年公开信息口径），不是实时接口。真实上线需要接高德/携程/文旅开放平台；项目里把它设计成可替换的数据层（`attractions.json` → 数据库/API），这部分可以写进"今后优化方向"。

---

## 11. 交付清单

- [x] 可运行后端（FastAPI + SQLite，4 个依赖）
- [x] 109 个景点数据（6 城）+ 61 条攻略知识库 + 天气查询与兜底
- [x] Agent 工具调用（5 个工具）、三级记忆、本地 RAG、成本闸门
- [x] 1~7 天行程、日期解析（含跨年）、不支持城市明确拒绝、按天气推荐室内外景点
- [x] 零依赖演示页 + Nuxt3 前端工程
- [x] 31 项自测脚本（含 mock 大模型验证 API 链路）
- [x] 界面截图：`docs/easy_trip_welcome_cover.png`（黄鹤楼夜景欢迎封面）、`docs/easy_trip_after_cover.png`（进入后的悬浮工作台）、`docs/easy_trip_api.png`（真实 API 模式 · 杭州 7 天）、`docs/easy_trip_budget.png`（北京 4 天 · 2 人 2500 预算 · 天安门开场）、`docs/easy_trip_multiturn.png`（多轮继承 · 1800 两人 · 最后一天西湖）、`docs/easy_trip_yellow_crane_night.png`（黄鹤楼夜景悬浮面板主题）、`docs/easy_trip_ui.png`（本地规则模式）
- [x] 实习报告可用素材 `docs/实习报告素材.md`





