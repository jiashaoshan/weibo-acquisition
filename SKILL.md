---
name: weibo-acquisition
version: 1.0.0
license: MIT
description: 微博评论区获客技能。双Cookie搜索+AI评论，纯爬虫实现（非BrowserWing），直接调用微博 Ajax API。
metadata:
  openclaw:
    emoji: "🐦"
    category: acquisition
  clawdbot:
    emoji: "🐦"
    requires:
      bins: ["python3"]
    env: ["DEEPSEEK_API_KEY"]
    category: "acquisition"
    tags: ["weibo", "acquisition", "comment", "ai"]
---

# 微博评论区获客

AI 驱动的微博全自动获客方案。基于 DeepSeek API + 微博 Ajax API，**双 Cookie 会话隔离**绕开微博反爬。

## 核心思路

```
搜索Cookie → 搜索微博 → 提取mid
评论Cookie → LLM生成评论 → API发送  （独立会话，互不污染）
```

微博反爬特殊：搜索和评论在同一会话中会触发 403 限流。本技能通过**双 Cookie 分离**解决此问题。

## 功能矩阵

| 功能 | 说明 | 技术栈 |
|------|------|--------|
| 🔍 关键词搜索 | 微博 Ajax API 搜索，提取 mid/内容/作者/时间 | 微博 API + requests |
| 🤖 AI 关键词生成 | LLM 根据产品 URL 动态生成搜索词 | DeepSeek API |
| 📝 AI 评论生成 | LLM 读微博内容 → 批量生成自然评论 | DeepSeek API  |
| 💬 API 评论 | curl POST 直接发评论（双 Cookie 隔离） | curl + 微博 API |
| 🛡️ 反爬保护 | 双 Cookie 隔离 + 时段控制 + 日/小时上限 + 随机延迟 | - |

## 架构

```
产品链接 → LLM 生成关键词(5个)
    ↓
搜索Cookie → 搜索微博 API → 提取 mid/text/user/时间
    ↓
去重 → 时间过滤(7天内) → 过滤已评论
    ↓
LLM 生成批量评论
    ↓
评论Cookie → curl POST 逐条发送
    ↓
持久化历史(JSON去重)
```

## 前置条件

- Python 3.8+
- DeepSeek API Key（环境变量 `DEEPSEEK_API_KEY`，或配置在 `~/.openclaw/openclaw.json`）
- 两个微博登录 Cookie（见下方配置）

## 配置

### 1. DeepSeek API Key

```bash
export DEEPSEEK_API_KEY=sk-xxx
```

或在 `~/.openclaw/openclaw.json` 的 `env` 中添加。

### 2. 微博 Cookie（关键：需要两个独立会话）

打开**两个隐身窗口**登录同一微博账号：

```
窗口1（搜索用）→ F12 → Cookies → 复制全部 → WEIBO_COOKIE
窗口2（评论用）→ F12 → Cookies → 复制全部 → WEIBO_COMMENT_COOKIE
```

编辑 `weibo.env`：

```env
WEIBO_COOKIE="搜索窗口的Cookie"
WEIBO_COMMENT_COOKIE="评论窗口的Cookie"
XSRF_TOKEN="从Cookie中提取的XSRF-TOKEN值"
```

### 3. 反爬配置

编辑 `config/filter.json`：

```json
{
  "max_comments_per_run": 5,
  "max_comments_per_day": 100,
  "max_comments_per_hour": 20,
  "base_interval_seconds": 120,
  "max_article_age_days": 7,
  "active_hours_start": 8,
  "active_hours_end": 23
}
```

## 快速使用

```bash
cd ~/.openclaw/workspace/skills/weibo-acquisition

# 测试模式（不真实评论）
python3 scripts/weibo_acquisition.py -u "https://你的产品链接" -n "产品名" --dry-run

# 真发 1 条
python3 scripts/weibo_acquisition.py -u "https://你的产品链接" -n "产品名" -m 1

# 指定关键词（跳过LLM生成）
python3 scripts/weibo_acquisition.py -u "https://你的产品链接" -k "大模型,AI接口" -m 2
```

## API 端点

| 用途 | 端点 | 方法 |
|------|------|------|
| 搜索 | `weibo.com/ajax/statuses/search?q={词}&page=1` | GET |
| 发评论 | `weibo.com/ajax/comments/create` | POST |
| 读评论 | `weibo.com/ajax/statuses/buildComments` | GET |

## 反爬策略

| 策略 | 值 |
|------|-----|
| 工作时段 | 8:00-23:00 |
| 每日评论上限 | 100 条 |
| 每小时评论上限 | 20 条 |
| 评论间隔 | 120s + 随机抖动 40% |
| 搜索间隔 | 15-25s 随机 |
| 时间过滤 | 只评论 7 天内的微博 |

## 故障排查

| 现象 | 原因 | 解决方案 |
|------|------|---------|
| 搜索 0 条 | Cookie 过期 | 重新登录获取新 Cookie |
| 评论 403 | 评论 Cookie 被搜索污染 | 确保评论窗口没做过搜索 |
| 评论 403(持续) | Cookie 过期 | 两个窗口都重新登录 |
| LLM 不可用 | API Key 未配置 | 检查 DEEPSEEK_API_KEY |
| "missing csrf token" | XSRF-TOKEN 错误 | 重新从 Cookie 中提取 |

## 文件结构

```
weibo-acquisition/
├── SKILL.md               ← OpenClaw 技能定义
├── weibo.env              ← Cookie 配置（.gitignore）
├── weibo.env.example      ← 配置模板
├── config/
│   └── filter.json        ← 反爬/限流配置
├── scripts/
│   ├── weibo_llm.py       ← LLM 模块（关键词+评论生成）
│   └── weibo_acquisition.py ← 主脚本
├── templates/
│   └── comment-prompt.md  ← 评论生成提示词
└── data/
    └── commented-history.json ← 评论历史（运行时自动创建）
```
