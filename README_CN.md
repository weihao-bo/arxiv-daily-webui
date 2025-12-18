# arXiv Monitor

[English](README.md) | [中文](README_CN.md)

基于 LangGraph + LangChain 构建的智能 arXiv 论文监控与分析系统。**不同于简单的关键词检索**，本系统通过 LLM 理解你的研究意图，智能筛选真正相关的论文。

## 核心亮点

**🎯 研究意图理解，而非关键词匹配**

输入你的研究主题（支持自然语言长句），系统会自动提取结构化的研究意图，理解你真正关心的研究方向、技术点和应用场景，从而精准匹配相关论文。

**📊 三阶段漏斗筛选**

从数百篇论文中高效筛选出最相关的内容：
- **阶段1 粗排**：仅根据标题快速过滤，剔除明显不相关的论文
- **阶段2 摘要分析**：结合标题和摘要深入判断相关性
- **阶段3 PDF 深度分析**：下载全文，提取研究动机、核心方法、实验结论

## 界面预览

### 任务管理与执行

| 任务管理 | 执行队列 |
|:--------:|:--------:|
| ![任务管理](assets/screenshots/jobs_page.png) | ![执行队列](assets/screenshots/queue_page.png) |
| 管理多个监控任务，支持灵活的定时调度 | 实时进度跟踪，各阶段筛选结果可视化 |

### 新建任务配置

| 监控主题与筛选配置 | 定时执行设置 |
|:------------------:|:------------:|
| ![新建任务](assets/screenshots/new_task.png) | ![定时配置](assets/screenshots/new_task2.png) |
| 输入研究主题（自然语言），配置三阶段漏斗参数 | 灵活的定时配置，贴心的 arXiv 更新时间提示 |

### 邮件报告示例

| 统计摘要与论文列表 | 研究意图与深度分析 |
|:------------------:|:------------------:|
| ![邮件报告1](assets/screenshots/email.png) | ![邮件报告2](assets/screenshots/email2.png) |
| 一目了然的筛选统计，论文列表含一句话亮点 | LLM 提取的研究意图，每篇论文的深度分析 |

## 主要功能

- **智能意图理解**：输入研究主题（支持中文自然语言），自动提取结构化研究意图，理解你真正关心的方向
- **三阶段漏斗筛选**：粗排（仅标题）→ 摘要分析 → PDF 深度分析，高效过滤噪音
- **RSS + API 混合策略**：today 模式使用 RSS Feed（实时获取），历史查询使用 Search API
- **深度分析报告**：每篇论文提取研究动机、核心方法、主要实验、结论启示、局限性
- **多渠道通知**：支持邮件和飞书/Lark/Slack Webhook 推送
- **Web UI 管理**：可视化任务配置、执行队列监控、定时调度（基于系统 Crontab，Web UI 关闭后任务照常执行）

## 快速开始

### 1. 环境要求

- Python 3.11+
- [uv](https://docs.astral.sh/uv/)（推荐）或 pip

### 2. 安装

```bash
# 克隆仓库
git clone https://github.com/yourusername/arxiv-monitor.git
cd arxiv_monitor

# 安装 uv（如果没有）
pip install uv

# 安装依赖
uv sync
```

### 3. 配置

#### 3.1 环境变量

```bash
# 复制环境变量模板
cp .env.example .env

# 编辑 .env 文件，填入你的 API Key
```

`.env` 文件中需要的环境变量：

```bash
# LLM API Key（根据你使用的服务商配置）
OPENAI_API_KEY=sk-xxx           # OpenAI 官方
GEMINI_API_KEY=xxx              # Google Gemini
DEEPSEEK_API_KEY=xxx            # DeepSeek
OPENROUTER_API_KEY=xxx          # OpenRouter

# 邮件通知（如需启用）
SMTP_PASSWORD=xxx

# LangSmith（可选，用于调试）
LANGSMITH_TRACING=false
LANGSMITH_API_KEY=lsv2_xxx
```

#### 3.2 配置文件

```bash
# 复制配置模板
cp config.example.yaml config.yaml

# 编辑 config.yaml 进行配置
```

### 4. 运行 Web UI（推荐）

```bash
# 前台运行
uv run arxiv-monitor-web

# 后台运行（关闭终端不影响）
./start_webui.sh start

# 其他命令
./start_webui.sh restart  # 重启
./start_webui.sh stop     # 停止
./start_webui.sh status   # 查看状态
./start_webui.sh logs     # 查看日志
```

打开浏览器访问 http://localhost:8907

### 5. 运行 CLI 模式（可选）

```bash
# 使用 config.yaml 配置运行
uv run arxiv-monitor

# 或
uv run python -m arxiv_monitor
```

## 配置说明

### LLM 服务商配置

系统支持多种 LLM 服务商。在 `config.yaml` 中配置：

```yaml
providers:
  # OpenAI 官方
  openai:
    type: "openai"
    api_key_env: "OPENAI_API_KEY"
    models:
      - "gpt-4o"
      - "gpt-4o-mini"

  # Google Gemini（通过 OpenAI 兼容 API）
  gemini:
    type: "openai_compatible"
    base_url: "https://generativelanguage.googleapis.com/v1beta/openai/"
    api_key_env: "GEMINI_API_KEY"
    models:
      - "gemini-2.0-flash"

  # DeepSeek
  deepseek:
    type: "openai_compatible"
    base_url: "https://api.deepseek.com/v1"
    api_key_env: "DEEPSEEK_API_KEY"
    models:
      - "deepseek-chat"

  # OpenRouter（访问多种模型）
  openrouter:
    type: "openai_compatible"
    base_url: "https://openrouter.ai/api/v1"
    api_key_env: "OPENROUTER_API_KEY"
    models:
      - "anthropic/claude-3.5-sonnet"

# 模型选择
llm:
  keyword_model: "openai:gpt-4o-mini"    # 用于意图提取、粗排
  analysis_model: "openai:gpt-4o-mini"   # 用于摘要分析、PDF 深度分析
```

### 邮件配置

```yaml
email:
  enabled: true
  smtp_server: "smtp.qq.com"      # QQ邮箱: smtp.qq.com, Gmail: smtp.gmail.com
  smtp_port: 465                   # QQ邮箱: 465 (SSL), Gmail: 587 (TLS)
  sender_email: "your-email@qq.com"
  recipients:
    - "recipient1@example.com"
    - "recipient2@example.com"
```

**SMTP 密码**：在 `.env` 文件中设置 `SMTP_PASSWORD`
- QQ 邮箱：使用授权码（设置 → 账户 → POP3/SMTP服务 → 生成授权码）
- Gmail：使用[应用专用密码](https://support.google.com/accounts/answer/185833)

### 飞书/Lark/Webhook 通知

```yaml
lark:
  enabled: true
  # 飞书（中国版）
  webhook_url: "https://open.feishu.cn/open-apis/bot/v2/hook/xxx"
  # Lark（国际版）
  # webhook_url: "https://open.larksuite.com/open-apis/bot/v2/hook/xxx"
```

**如何获取 Webhook URL**：
1. 在飞书/Lark 群组中创建机器人
2. 进入机器人设置 → Webhook
3. 复制 Webhook URL

### 三阶段漏斗配置

```yaml
coarse_rank:
  threshold: 2      # 粗排阈值 (1-5)，低于此值的论文被过滤
  top_k: 40         # 粗排后最多保留多少篇
  batch_size: 10    # 每批处理的论文数

abstract_rank:
  threshold: 3      # 摘要分析阈值 (1-5)
  top_k: 20         # 摘要分析后最多保留多少篇
```

### arXiv 分类

```yaml
arxiv:
  default_categories:
    - "cs.CL"    # 计算语言学
    - "cs.LG"    # 机器学习
    - "cs.AI"    # 人工智能
    - "cs.CV"    # 计算机视觉
```

## Web UI 功能说明

### 任务管理

- 创建/编辑/删除监控任务
- 配置研究主题（支持中文长句子）
- 设置时间范围：today / 3days / week
- 设置分析模式：仅摘要 / 含 PDF 全文
- 配置三阶段漏斗参数

### 执行队列

- 实时查看任务进度（自动刷新）
- 查看各阶段筛选结果
- 支持取消运行中的任务
- 预览定时任务调度

### 系统设置

- LLM 服务商配置
- 邮件 SMTP 配置
- arXiv 分类过滤
- 飞书 Webhook 配置

## 工作流程

```
用户输入主题 → 研究意图提取 → 获取论文（RSS/API）→ 条件性去重
                                                    ↓
                              粗排（仅标题，threshold + top_k）
                                                    ↓
                           摘要分析（标题+摘要，threshold + top_k）
                                                    ↓
                              PDF 深度分析（并发 Worker）
                                                    ↓
                              聚合结果 → 生成报告 → 邮件/飞书通知
```

## 目录结构

```
arxiv_monitor/
├── src/arxiv_monitor/
│   ├── core/             # 核心模块（配置、数据库、进度上报）
│   ├── graph/            # LangGraph 工作流
│   │   ├── nodes/        # 工作流节点
│   │   ├── workflow.py   # 流程编排
│   │   └── state.py      # 状态定义
│   ├── web/              # Streamlit Web UI
│   │   ├── views/        # 页面视图
│   │   └── services/     # 后台服务
│   ├── schemas/          # Pydantic 数据模型
│   └── prompts/          # Prompt 模板
├── data/                 # 数据库和 PDF 缓存
├── outputs/              # 生成的报告
├── templates/            # Jinja2 报告模板
├── config.example.yaml   # 配置模板
├── .env.example          # 环境变量模板
└── start_webui.sh        # Web UI 启动脚本
```

## 常见问题

### Q: today 模式获取不到论文？

arXiv RSS Feed 在美东时间 20:00（北京时间次日 08:00/09:00）更新。如果在更新前运行，可能获取不到当天论文。

### Q: 周末运行没有论文？

arXiv 周末不更新，系统会自动回退到周五的数据。

### Q: 如何跳过已分析的论文？

- **定时任务**：自动去重，同一任务下已分析的论文不会重复分析
- **手动执行**：不去重，返回时间范围内所有论文

### Q: Web UI 如何后台运行？

使用 `./start_webui.sh start` 启动，关闭终端后服务继续运行。任务配置保存在数据库中，重启后自动恢复。

## 致谢

本项目的实现参考了以下优秀项目：

- [zotero-arxiv-daily](https://github.com/TideDra/zotero-arxiv-daily) - arXiv 论文自动追踪与管理
- [Algorithm-Practice-in-Industry](https://github.com/Doragd/Algorithm-Practice-in-Industry) - 工业界算法实践

## 许可证

MIT
