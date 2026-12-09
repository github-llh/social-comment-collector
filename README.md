# 抖音 / 小红书 评论采集器

按关键词检索抖音视频与小红书笔记，采集这些内容下的评论。本地运行，带网页控制台和 CLI 两个入口。

```
emic 任务：关键词 → 内容列表 → 逐条打开 → 评论区翻页 → SQLite → 表格 / CSV / Excel
```

---

## 为什么这样实现

两个平台的搜索与评论接口都带前端签名（抖音 `a_bogus`、小红书 `x-s` / `x-t`），签名算法随前端发布滚动变化。逆向签名意味着每次平台发版都可能失效。

这里的做法是**不碰签名**：用 Playwright 驱动一个真实的、你登录过的 Chrome，让页面自己发请求、自己算签名，程序只做两件事——拦截页面发出的接口响应、解析 JSON 结构化入库。

| | 浏览器自动化（本项目） | 逆向签名直连 |
|---|---|---|
| 抗平台改版 | 强（签名变了也照常工作） | 弱（发版即失效） |
| 速度 | 慢，单条约 3–8 秒 | 快 |
| 需要人 | 首次扫码登录一次 | 需要维护签名脚本 |
| 封号风险 | 低（真实浏览器节奏） | 高（高频无头请求） |

代价是慢和需要本机可见的浏览器窗口。换来的是能长期用。

补充一个容易被忽略的事实：**抖音的搜索结果不走接口**。搜索页把结果服务端渲染进
`[data-e2e="scroll-list"]`，浏览器根本不会发 `/aweme/v1/web/general/search/single/`；
绕过页面自己拼这个请求，会因为缺少 SPA 计算的 `a_bogus` 返回 `search_nil_type: verify_check`。
所以本项目：**搜索以 DOM 提取为主、接口为辅；评论以接口拦截为主、DOM 兜底**。

小红书同理，搜索页也是服务端渲染，且每张卡片里有两条链接：一条隐藏的
`/explore/{id}`（不带 token）和一条带 `xsec_token` 的封面链接。只有后者能打开详情页，
所以卡片按 `section.note-item[data-note-id]` 定位、token 从卡片内带 `xsec_token` 的链接提取。

接口路径一律**不绑版本号**（`/comment/page` 而不是 `/v1/comment/page`）：小红书评论接口
已经从 v1 升到 v2，写死版本会一条都拦不到。

---

## 快速开始

```bash
cd /Users/lilinhan/company/sy/plugin/social-comment-collector
./run.sh                 # 建 .venv → 装依赖 → 起服务
```

打开 <http://127.0.0.1:8899>：

1. 点右上角「**抖音：未登录**」→ 弹出 Chrome 窗口 → 扫码登录 → 徽标变绿
2. 同样登录小红书
3. 填关键词、内容条数、每内容评论数 → 开始采集
4. 右侧表格看评论，顶部按钮导出 CSV / Excel

扫完码会自动跑一次「自检」，把搜索页的选择器命中数和结论写进日志。采不到时点左下角
**「采不到？诊断当前关键词」**，它会打开页面、报告登录态 / 页面状态 / 接口请求 / 截图，
比看日志猜快得多。

`./run.sh` 只做一次环境准备；之后再次运行直接起服务。

### 浏览器模式（重要）

默认 `SCC_USE_CDP=true`：程序**不自己启动浏览器**，而是用调试端口接管本机真实的 Chrome。

原因：Playwright 直接 launch 的浏览器带自动化指纹，抖音会直接弹验证码，**而且滑块在窗口里人工都拖不动**——不是操作问题。改成接管真实 Chrome 后验证码可以正常通过（这也是 MediaCrawler 等项目的默认做法）。

行为：
- 点「登录」或开始采集时，程序用 `--remote-debugging-port` 启动一个独立 Chrome（profile 在 `profiles/<平台>`），窗口是正常浏览器
- 采集结束后只断开控制连接，Chrome 窗口保留，下次复用
- 关掉 Chrome 窗口后再采集，程序会自动重新拉起

如果本机没有 Chrome，会回退到 Edge；想改回自带内核：`SCC_USE_CDP=false`。

### 登录态

- 每个平台一个独立的浏览器 profile：`profiles/douyin`、`profiles/xhs`
- 每次登录 / 采集 / 诊断结束后都会关闭该平台的浏览器，避免 profile 被长期占用（关闭后登录态仍在磁盘上）
- 扫码一次后长期有效，重启服务不需要重登
- 登录态失效时，任务会停在「需人工处理」并给出原因，重新登录后点任务上的「继续」即可（已完成的内容不会重复采）
- `.state.json` 里记录上次检测时间和登录结果

> 首次登录必须是有界面模式（`SCC_HEADLESS=false`，默认值）。

---

## 使用

### 网页控制台

| 区域 | 作用 |
|---|---|
| 顶部徽标 | 两平台登录态；点一下重新登录 |
| 新建任务 | 平台 / 关键词 / 内容条数 / 每内容评论数 / 排序（综合·最新·最热）/ 时间范围 |
| 任务列表 | 状态、进度、内容数与评论数；进行中可停止，失败/需处理可继续 |
| 采集结果 | 分页表格，支持按评论内容或作者过滤；导出 CSV / Excel |
| 运行日志 | 当前任务的逐条事件（搜索、每条内容、错误、风控） |

### CLI

```bash
# 登录（会弹浏览器窗口）
./.venv/bin/python -m app.cli login --platform douyin
./.venv/bin/python -m app.cli login --platform xhs

# 采集并导出
./.venv/bin/python -m app.cli collect --platform douyin --keyword "露营" \
    --max-contents 20 --max-comments 200 --sort latest --out ~/Desktop/dy.csv

# 导出已有任务
./.venv/bin/python -m app.cli export --task 3 --format xlsx --out ~/Desktop/xhs.xlsx

# 看任务列表
./.venv/bin/python -m app.cli tasks

# 采不到时先诊断
./.venv/bin/python -m app.cli doctor --platform douyin --keyword 露营
```

CLI 与网页共用同一个 SQLite，任务在两边都能看到。

---

## 采集了什么

**内容（content）**：平台、内容 ID、标题、作者、链接、发布时间、点赞数、评论数、`xsec_token`（小红书）。

**评论（comment）**：平台、内容 ID、评论 ID、父评论 ID、是否回复、正文、点赞数、IP 属地、评论时间、作者名/ID、子评论数。

导出列与界面一致，时间转成 `YYYY-MM-DD HH:MM:SS`，CSV 带 UTF-8 BOM，Excel 直接双击打开不乱码。

---

## 已知限制

| 限制 | 说明 |
|---|---|
| **抖音只能有界面运行** | 实测 headless 打开抖音首页直接返回「验证码中间页」，所以抖音无论配置如何都强制有界面 |
| **小红书需要 `xsec_token`** | 它挂在搜索结果卡片的封面链接上，程序从卡片里提取并保存；缺 token 时会先尝试直接打开，仍失败则跳过该条 |
| **抖音搜索靠 DOM** | 搜索结果只在页面里，不在接口里；平台改版时优先看 `[data-e2e="scroll-list"]` 是否还在 |
| **时间范围仅抖音生效** | 小红书搜索接口没有对应的时间过滤参数，该选项会被忽略 |
| **只采一级评论 + 接口内嵌回复** | 两个平台的评论接口默认带前几条子评论；全量二级回复需要逐条点开「展开回复」，未实现 |
| **单任务串行** | 浏览器 profile 不能同时被两个会话打开，任务排队执行 |
| **平台改版** | 改 `app/collectors/*.py` 里的 URL 匹配串与 `app/parsers.py` 的字段映射即可，`raw_json` 保留了原始响应便于比对 |
| **不做验证码绕过** | 命中风控时任务暂停，等你在浏览器窗口手动完成，然后点「继续」 |

---

## 配置

`.env`（首次运行由 `.env.example` 自动生成）：

| 变量 | 默认 | 说明 |
|---|---|---|
| `SCC_HOST` / `SCC_PORT` | `127.0.0.1` / `8899` | 服务监听地址 |
| `SCC_HEADLESS` | `false` | 小红书是否无界面；抖音不受此影响，始终有界面 |
| `SCC_BROWSER_CHANNEL` | `chrome` | `chrome` 复用本机 Chrome；`chromium` 用 Playwright 自带内核（需 `playwright install chromium`） |
| `SCC_PROFILE_DIR` | `profiles` | 登录态目录 |
| `SCC_PAGE_TIMEOUT` / `SCC_NAV_TIMEOUT` | `45` / `60` | 元素 / 导航超时（秒） |
| `SCC_MIN_DELAY` / `SCC_MAX_DELAY` | `1.2` / `2.6` | 页面动作之间的随机间隔 |
| `SCC_CONTENT_GAP` | `3.0` | 相邻内容之间的基础间隔 |
| `SCC_MAX_CONTENTS` / `SCC_MAX_COMMENTS` | `50` / `300` | 默认采集量（任务未显式指定时） |
| `SCC_DB_PATH` | `data/collector.db` | SQLite 路径 |

---

## 目录结构

```
social-comment-collector/
├── run.sh                 一键装依赖并启动
├── app/
│   ├── main.py            FastAPI 入口
│   ├── config.py          SCC_* 配置
│   ├── db.py              SQLite 表结构与读写
│   ├── models.py          领域对象
│   ├── parsers.py         接口 JSON → 对象（纯函数，可单测）
│   ├── dom.py             DOM 提取与卡片解析（抖音搜索、评论兜底）
│   ├── doctor.py          诊断：登录态 / 登录墙 / 选择器 / 接口 / 截图
│   ├── browser.py         Playwright 持久化上下文 / 登录 / 风控探测
│   ├── jobs.py            单 worker 任务队列与状态机
│   ├── exporters.py       CSV / XLSX
│   ├── cli.py             命令行
│   ├── collectors/
│   │   ├── base.py        响应拦截、滚动加载、限速
│   │   ├── douyin.py      抖音
│   │   └── xhs.py         小红书
│   ├── routers/           tasks / data / auth
│   └── static/index.html  控制台
├── tests/                 离线单测 + fixtures
├── profiles/              登录态（gitignore）
└── data/                  SQLite 与导出文件（gitignore）
```

---

## 测试

```bash
./.venv/bin/python -m pytest
```

覆盖解析容错（`1.2万`、毫秒时间戳、广告位条目、内嵌回复）、入库幂等、分页过滤、CSV/XLSX 往返。全部离线，不需要登录。

---

## 故障排查

| 现象 | 原因与处理 |
|---|---|
| 任务变「需人工处理」并提示验证码 | 在弹出的浏览器窗口手动过验证，然后点任务上的「继续」 |
| `登录态缺失` | 点右上角徽标重新扫码 |
| `笔记详情页无法浏览（xsec_token 可能已过期）` | 重跑该任务；搜索结果会带回新的 token |
| `连续 3 个内容采集失败，已中止` | 多半触发限流：调小 `max_contents` / `max_comments`，隔十几分钟再跑 |
| 浏览器启动失败 | `SCC_BROWSER_CHANNEL=chromium` 并执行 `./.venv/bin/python -m playwright install chromium` |
| 页面能打开但抓不到评论 | 先跑 `doctor`；接口路径变了就改 `app/collectors/*.py` 里的 `COMMENT_MARK` |
| `正在现有的浏览器会话中打开` | 上一次浏览器没退出、占着 profile；程序会在启动前自动清理，若仍出现就手动结束占用该 `profiles/<平台>` 的 Chrome |
| 不知道卡在哪一步 | `./.venv/bin/python -m app.cli doctor --platform douyin --keyword 露营`，看结论、截图和接口列表 |

---

## 使用边界

采集范围限于登录后可见的公开内容，用于个人研究与数据分析。请控制采集频率、遵守平台服务条款；建议使用不重要的账号。本项目不提供验证码绕过、代理池、批量账号轮换等能力——那类手段才是账号风险的来源。

---

## 打包成 Windows exe

GitHub Actions 会在 `windows-latest` 上自动构建，产物在 Actions 页面的
Artifacts 里下载：`SocialCommentCollector-windows.zip`（含 exe、`.env.example`、README）。

本地打包（在目标平台上执行）：

```bash
pip install -r requirements.txt pyinstaller
pyinstaller packaging/scc.spec --noconfirm
```

产物：`dist/SocialCommentCollector.exe`（单文件，双击即启动并自动打开控制台）。

- exe **依赖本机已安装的 Google Chrome**（`SCC_BROWSER_CHANNEL=chrome`），不内置浏览器内核，体积因此小很多
- `.env` 放在 exe 同级目录；`profiles/`（登录态）、`data/`（数据库与导出）也在 exe 同级生成
- 首次运行请在 exe 同级的 `.env` 里确认端口没被占用

## 持续集成

`.github/workflows/ci.yml` 两个 job：

| job | 内容 |
|---|---|
| `test` | Ubuntu + Python 3.10：`pyflakes` 静态检查 + `pytest`（全部离线用例） |
| `build-exe` | Windows + PyInstaller 打包，产出 exe 并上传 Artifact（`test` 通过才会跑） |

推送到 `main` 或提 PR 即触发。
