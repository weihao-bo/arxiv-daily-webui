# arXiv Monitor

[English](README.md) | [中文](README_CN.md)

An intelligent arXiv paper monitoring and analysis system built with LangGraph + LangChain. **Unlike simple keyword search**, this system understands your research intent through LLM to intelligently filter truly relevant papers.

## Key Highlights

**🎯 Research Intent Understanding, Not Keyword Matching**

Enter your research topic (supports natural language), and the system automatically extracts structured research intent, understanding the research directions, technical points, and application scenarios you truly care about, enabling precise paper matching.

**📊 Three-Stage Funnel Filtering**

Efficiently filter the most relevant content from hundreds of papers:
- **Stage 1 Coarse Ranking**: Quick filtering based on title only, removing obviously irrelevant papers
- **Stage 2 Abstract Analysis**: Deep relevance judgment combining title and abstract
- **Stage 3 PDF Deep Analysis**: Download full text, extract research motivation, core methods, experimental conclusions

## Screenshots

### Task Management & Execution

| Task Management | Execution Queue |
|:---------------:|:---------------:|
| ![Task Management](assets/screenshots/jobs_page.png) | ![Execution Queue](assets/screenshots/queue_page.png) |
| Manage multiple monitoring tasks with flexible scheduling | Real-time progress tracking, visualized filtering results |

### Create New Task

| Topic & Filtering Config | Scheduling Settings |
|:------------------------:|:-------------------:|
| ![New Task](assets/screenshots/new_task.png) | ![Schedule Config](assets/screenshots/new_task2.png) |
| Enter research topic (natural language), configure funnel parameters | Flexible scheduling with helpful arXiv update time tips |

### Email Report Example

| Statistics & Paper List | Research Intent & Deep Analysis |
|:-----------------------:|:-------------------------------:|
| ![Email Report 1](assets/screenshots/email.png) | ![Email Report 2](assets/screenshots/email2.png) |
| Clear filtering statistics, paper list with one-line highlights | LLM-extracted research intent, deep analysis for each paper |

## Features

- **Smart Intent Understanding**: Input your research topic (supports natural language), automatically extract structured research intent to understand what you truly care about
- **Three-Stage Funnel Filtering**: Coarse ranking (title only) → Abstract analysis → PDF deep analysis, efficiently filtering noise
- **RSS + API Hybrid Strategy**: Today mode uses RSS Feed (real-time), historical queries use Search API
- **Deep Analysis Reports**: Extract research motivation, core methods, main experiments, conclusions, and limitations for each paper
- **Multi-Channel Notifications**: Support Email and Lark/Feishu/Slack webhook push
- **Web UI Management**: Visual task configuration, execution queue monitoring, scheduled tasks (based on system Crontab, tasks run even when Web UI is closed)

## Quick Start

### 1. Prerequisites

- Python 3.11+
- [uv](https://docs.astral.sh/uv/) (recommended) or pip

### 2. Installation

```bash
# Clone the repository
git clone https://github.com/yourusername/arxiv-monitor.git
cd arxiv_monitor

# Install uv (if not already installed)
pip install uv

# Install dependencies
uv sync
```

### 3. Configuration

#### 3.1 Environment Variables

```bash
# Copy environment template
cp .env.example .env

# Edit .env file with your API keys
```

Required environment variables in `.env`:

```bash
# LLM API Key (configure based on your provider)
OPENAI_API_KEY=sk-xxx           # OpenAI official
GEMINI_API_KEY=xxx              # Google Gemini
DEEPSEEK_API_KEY=xxx            # DeepSeek
OPENROUTER_API_KEY=xxx          # OpenRouter

# Email notification (if enabled)
SMTP_PASSWORD=xxx

# LangSmith (optional, for debugging)
LANGSMITH_TRACING=false
LANGSMITH_API_KEY=lsv2_xxx
```

#### 3.2 Config File

```bash
# Copy config template
cp config.example.yaml config.yaml

# Edit config.yaml with your settings
```

### 4. Run Web UI (Recommended)

```bash
# Foreground run
uv run arxiv-monitor-web

# Background run (survives terminal close)
./start_webui.sh start

# Other commands
./start_webui.sh restart  # Restart
./start_webui.sh stop     # Stop
./start_webui.sh status   # Check status
./start_webui.sh logs     # View logs
```

Open browser at http://localhost:8907

### 5. Run CLI Mode (Optional)

```bash
# Use config.yaml settings
uv run arxiv-monitor

# Or
uv run python -m arxiv_monitor
```

## Configuration Guide

### LLM Provider Configuration

The system supports multiple LLM providers. Configure in `config.yaml`:

```yaml
providers:
  # OpenAI Official
  openai:
    type: "openai"
    api_key_env: "OPENAI_API_KEY"
    models:
      - "gpt-4o"
      - "gpt-4o-mini"

  # Google Gemini (via OpenAI-compatible API)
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

  # OpenRouter (access multiple models)
  openrouter:
    type: "openai_compatible"
    base_url: "https://openrouter.ai/api/v1"
    api_key_env: "OPENROUTER_API_KEY"
    models:
      - "anthropic/claude-3.5-sonnet"

# Model selection
llm:
  keyword_model: "openai:gpt-4o-mini"    # For intent extraction, coarse ranking
  analysis_model: "openai:gpt-4o-mini"   # For abstract analysis, PDF deep analysis
```

### Email Configuration

```yaml
email:
  enabled: true
  smtp_server: "smtp.gmail.com"     # Gmail: smtp.gmail.com, QQ: smtp.qq.com
  smtp_port: 587                     # Gmail: 587 (TLS), QQ: 465 (SSL)
  sender_email: "your-email@gmail.com"
  recipients:
    - "recipient1@example.com"
    - "recipient2@example.com"
```

**SMTP Password**: Set `SMTP_PASSWORD` in `.env` file (for Gmail, use [App Password](https://support.google.com/accounts/answer/185833))

### Lark/Feishu/Webhook Notification

```yaml
lark:
  enabled: true
  # Lark (International)
  webhook_url: "https://open.larksuite.com/open-apis/bot/v2/hook/xxx"
  # Feishu (China)
  # webhook_url: "https://open.feishu.cn/open-apis/bot/v2/hook/xxx"
```

**How to get webhook URL**:
1. Create a bot in your Lark/Feishu group
2. Go to Bot settings → Webhook
3. Copy the webhook URL

### Three-Stage Funnel Configuration

```yaml
coarse_rank:
  threshold: 2      # Coarse ranking threshold (1-5)
  top_k: 40         # Max papers after coarse ranking
  batch_size: 10    # Papers per batch

abstract_rank:
  threshold: 3      # Abstract analysis threshold (1-5)
  top_k: 20         # Max papers after abstract analysis
```

### arXiv Categories

```yaml
arxiv:
  default_categories:
    - "cs.CL"    # Computational Linguistics
    - "cs.LG"    # Machine Learning
    - "cs.AI"    # Artificial Intelligence
    - "cs.CV"    # Computer Vision
```

## Web UI Features

### Task Management

- Create/Edit/Delete monitoring tasks
- Configure research topic (supports long sentences)
- Set time range: today / 3days / week
- Set analysis mode: abstract only / with PDF full text
- Configure three-stage funnel parameters

### Execution Queue

- Real-time task progress (auto-refresh)
- View filtering results at each stage
- Cancel running tasks
- Preview scheduled task schedule

### System Settings

- LLM Provider configuration
- Email SMTP configuration
- arXiv category filtering
- Lark webhook configuration

## Workflow

```
User Input Topic → Intent Extraction → Fetch Papers (RSS/API) → Deduplication
                                                                    ↓
                              Coarse Ranking (title only, threshold + top_k)
                                                                    ↓
                           Abstract Analysis (title+abstract, threshold + top_k)
                                                                    ↓
                              PDF Deep Analysis (concurrent Workers)
                                                                    ↓
                              Aggregate → Generate Report → Email/Lark Notification
```

## Directory Structure

```
arxiv_monitor/
├── src/arxiv_monitor/
│   ├── core/             # Core modules (config, database, progress)
│   ├── graph/            # LangGraph workflow
│   │   ├── nodes/        # Workflow nodes
│   │   ├── workflow.py   # Flow orchestration
│   │   └── state.py      # State definition
│   ├── web/              # Streamlit Web UI
│   │   ├── views/        # Page views
│   │   └── services/     # Background services
│   ├── schemas/          # Pydantic data models
│   └── prompts/          # Prompt templates
├── data/                 # Database and PDF cache
├── outputs/              # Generated reports
├── templates/            # Jinja2 report templates
├── config.example.yaml   # Config template
├── .env.example          # Environment variables template
└── start_webui.sh        # Web UI startup script
```

## FAQ

### Q: No papers found in "today" mode?

arXiv RSS Feed updates at 20:00 US Eastern time (08:00/09:00 Beijing time next day). Running before the update may return no papers.

### Q: No papers on weekends?

arXiv doesn't update on weekends. The system automatically falls back to Friday's data.

### Q: How to skip already analyzed papers?

- **Scheduled tasks**: Auto-deduplicate, papers analyzed under the same task won't be re-analyzed
- **Manual execution**: No deduplication, returns all papers in time range

### Q: How to run Web UI in background?

Use `./start_webui.sh start`. The service continues running after terminal closes. Task configurations are saved in database and auto-restored on restart.

## Acknowledgments

This project was inspired by and references the following excellent projects:

- [zotero-arxiv-daily](https://github.com/TideDra/zotero-arxiv-daily) - Automatic arXiv paper tracking and management
- [Algorithm-Practice-in-Industry](https://github.com/Doragd/Algorithm-Practice-in-Industry) - Algorithm practice in industry

## License

MIT
