#!/usr/bin/env python3
"""
微博评论区获客
功能：关键词搜索 → 时间过滤 → LLM批量评论 → API评论
纯爬虫实现（非 BrowserWing），直接调用微博 Ajax API。
"""
import os, sys, json, re, time, random, requests
from datetime import datetime, timedelta
from typing import List, Dict, Any, Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from weibo_llm import generate_keywords, generate_comments_batch

# ─── 路径 ────────────────────────────────────────────
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
SKILL_DIR = os.path.dirname(SCRIPT_DIR)
DATA_DIR = os.path.join(SKILL_DIR, "data")
HISTORY_FILE = os.path.join(DATA_DIR, "commented-history.json")
FILTER_FILE = os.path.join(SKILL_DIR, "config", "filter.json")
ENV_FILE = os.path.join(SKILL_DIR, "weibo.env")
os.makedirs(DATA_DIR, exist_ok=True)

# ─── 微博 API ────────────────────────────────────────
WEIBO_SEARCH_URL = "https://weibo.com/ajax/statuses/search"
WEIBO_COMMENT_URL = "https://weibo.com/ajax/comments/create"
WEIBO_COMMENT_READ_URL = "https://weibo.com/ajax/statuses/buildComments"

HEADERS_TEMPLATE = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
    "Accept": "application/json, text/plain, */*",
    "X-Requested-With": "XMLHttpRequest",
    "Referer": "https://weibo.com/",
}


# ═══════════════════════════════════════════════════════
#  配置 & Cookie
# ═══════════════════════════════════════════════════════

def load_config() -> dict:
    if os.path.exists(FILTER_FILE):
        with open(FILTER_FILE) as f:
            return json.load(f)
    return {}

def load_cookie_and_xsrf() -> tuple:
    """
    从 weibo.env 加载双 Cookie：
    - 搜索 Cookie（可反复使用，被标记也不影响搜索）
    - 评论 Cookie（干净会话，只用于发评论，不要搜索）
    
    Returns: (search_cookie, comment_cookie, xsrf)
    """
    search_cookie = os.environ.get("WEIBO_COOKIE", "")
    comment_cookie = os.environ.get("WEIBO_COMMENT_COOKIE", "")
    xsrf = os.environ.get("XSRF_TOKEN", "")

    if os.path.exists(ENV_FILE):
        with open(ENV_FILE, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line.startswith("#") or "=" not in line:
                    continue
                key, _, val = line.partition("=")
                val = val.strip().strip('"').strip("'")
                if key.strip() == "WEIBO_COOKIE" and val and not search_cookie:
                    search_cookie = val
                if key.strip() == "WEIBO_COMMENT_COOKIE" and val and not comment_cookie:
                    comment_cookie = val
                if key.strip() == "XSRF_TOKEN" and val and not xsrf:
                    xsrf = val

    if not search_cookie:
        raise ValueError("WEIBO_COOKIE 未配置")
    # 评论 Cookie 缺失时降级使用搜索 Cookie
    if not comment_cookie:
        print("[WARN] WEIBO_COMMENT_COOKIE 未配置，将使用搜索 Cookie（可能被限流）")
        comment_cookie = search_cookie
    if not xsrf:
        m = re.search(r'XSRF-TOKEN=([^;]+)', search_cookie)
        if m:
            xsrf = m.group(1)
    if not xsrf:
        raise ValueError("XSRF_TOKEN 未配置")
    return search_cookie, comment_cookie, xsrf

def load_history() -> list:
    if os.path.exists(HISTORY_FILE):
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return []

def save_history(history: list):
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(history, f, ensure_ascii=False, indent=2)


# ═══════════════════════════════════════════════════════
#  微博 API 调用
# ═══════════════════════════════════════════════════════

def _build_headers(xsrf: str) -> dict:
    h = dict(HEADERS_TEMPLATE)
    h["X-XSRF-TOKEN"] = xsrf
    return h


def search_weibo(keyword: str, cookie: str, xsrf: str, page: int = 1) -> List[Dict]:
    """搜索微博，返回帖子列表。每页约 40-50 条。"""
    url = f"{WEIBO_SEARCH_URL}?q={requests.utils.quote(keyword)}&page={page}"
    req_headers = _build_headers(xsrf)
    req_headers["Cookie"] = cookie
    try:
        resp = requests.get(url, headers=req_headers, timeout=20)
        resp.raise_for_status()
    except Exception as e:
        print(f"[WARN] 搜索 '{keyword}' 请求失败: {e}")
        return []
    try:
        data = resp.json()
    except json.JSONDecodeError:
        print(f"[WARN] 搜索 '{keyword}' 返回非 JSON: {resp.text[:100]}")
        return []

    statuses = data.get("statuses", [])
    if not isinstance(statuses, list):
        statuses = []

    result = []
    for s in statuses:
        mid = str(s.get("mid", ""))
        # 用 text_raw 获取纯文本（去掉 HTML 标签）
        text = s.get("text_raw", "") or s.get("text", "")
        user_info = s.get("user", {}) or {}
        screen_name = user_info.get("screen_name", "")
        created_at = s.get("created_at", "")
        result.append({
            "mid": mid,
            "text": _strip_html(text),
            "text_raw": text,
            "user": screen_name,
            "created_at": created_at,
        })
    print(f"[INFO] 搜索 '{keyword}' 找到 {len(result)} 条")
    return result


def post_comment(mid: str, comment: str, cookie: str, xsrf: str,
                 dry_run: bool = False) -> dict:
    """在指定微博下发表评论（使用 curl 避免 Python requests 的 Cookie 处理差异）"""
    if dry_run:
        print(f"[DRY-RUN] 评论: {comment[:50]}... → mid={mid}")
        return {"success": True, "message": "Dry run"}

    import subprocess
    from urllib.parse import quote as url_encode
    # curl 直接发送，URL 编码评论内容避免特殊字符问题
    data = f"id={mid}&mid={mid}&comment={url_encode(comment)}&st={xsrf}"
    cmd = [
        "curl", "-s", "--max-time", "20", "-X", "POST",
        "-H", "User-Agent: Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
        "-H", "Referer: https://weibo.com/",
        "-H", "Content-Type: application/x-www-form-urlencoded",
        "-H", "X-Requested-With: XMLHttpRequest",
        "-H", f"X-XSRF-TOKEN: {xsrf}",
        "-H", f"Cookie: {cookie}",
        "-d", data,
        "https://weibo.com/ajax/comments/create",
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=25)
        resp_data = json.loads(result.stdout)
        if resp_data.get("ok") == 1:
            comment_id = (resp_data.get("data", {}) or {}).get("id", mid)
            print(f"[INFO] ✅ 评论成功: mid={mid} cid={comment_id}")
            return {"success": True, "cid": comment_id}
        else:
            print(f"[WARN] 评论失败 mid={mid}: {resp_data.get('message', resp_data.get('msg',''))}")
            return {"success": False, "message": str(resp_data)}
    except Exception as e:
        print(f"[ERROR] 评论异常 mid={mid}: {e}")
        return {"success": False, "message": str(e)}


def _strip_html(text: str) -> str:
    """去掉 HTML 标签和多余空格"""
    text = re.sub(r'<[^>]+>', '', text)
    text = text.replace('&nbsp;', ' ').replace('&amp;', '&').replace('&lt;', '<').replace('&gt;', '>')
    text = re.sub(r'\s+', ' ', text)
    return text.strip()


# ═══════════════════════════════════════════════════════
#  反爬 & 限流
# ═══════════════════════════════════════════════════════

def check_rate_limit(history: list, config: dict) -> bool:
    now = datetime.now()
    today = now.strftime("%Y-%m-%d")
    this_hour = now.strftime("%Y-%m-%dT%H")

    today_count = sum(1 for h in history if h.get("commented_at", "").startswith(today))
    hour_count = sum(1 for h in history if h.get("commented_at", "").startswith(this_hour))

    max_day = config.get("max_comments_per_day", 100)
    max_hour = config.get("max_comments_per_hour", 20)

    if today_count >= max_day:
        print(f"[WARN] 今日评论已达上限 ({max_day})")
        return False
    if hour_count >= max_hour:
        print(f"[WARN] 本小时评论已达上限 ({max_hour})")
        return False

    hour = now.hour
    start = config.get("active_hours_start", 8)
    end = config.get("active_hours_end", 23)
    if hour < start or hour >= end:
        print(f"[WARN] 不在工作时段 ({start}:00-{end}:00)")
        return False
    return True


def filter_by_date(posts: list, max_age_days: int = 7) -> list:
    """只保留最近 max_age_days 天内的微博"""
    if not max_age_days or max_age_days <= 0:
        return posts
    cutoff = datetime.now() - timedelta(days=max_age_days)
    kept = []
    for p in posts:
        raw = p.get("created_at", "") or ""
        try:
            # 格式: "Fri Jun 13 17:37:08 +0800 2025" 或 "Thu May 21 14:48:23 +0800 2026"
            t = datetime.strptime(raw.strip(), "%a %b %d %H:%M:%S %z %Y")
            if t.replace(tzinfo=None) >= cutoff:
                kept.append(p)
        except ValueError:
            kept.append(p)  # 解析不了保留
    return kept


def anti_scrape_delay(config: dict):
    base = config.get("base_interval_seconds", 120)
    jitter = config.get("jitter_ratio", 0.4)
    delay = base * (1 + random.uniform(-jitter, jitter))
    delay = max(delay, 60)  # 微博至少 60 秒
    print(f"[INFO] 等待 {delay:.0f} 秒（反爬延迟）...")
    time.sleep(delay)


# ═══════════════════════════════════════════════════════
#  主流程
# ═══════════════════════════════════════════════════════

def acquire_comments(product_url: str, product_name: str = "",
                     keywords: List[str] = None, max_comments: int = 5,
                     dry_run: bool = False) -> dict:
    """微博评论区获客主流程"""
    config = load_config()
    max_comments = min(max_comments, config.get("max_comments_per_run", 5))
    cookie, comment_cookie, xsrf = load_cookie_and_xsrf()

    print(f"[INFO] 微博评论区获客: {product_url}")
    print(f"[INFO] 最大评论: {max_comments}")
    has_comment_cookie = comment_cookie != cookie
    print(f"[INFO] 双Cookie模式: {'✅ (搜索/评论分离)' if has_comment_cookie else '⚠️ (共用Cookie)'}")

    # 1. 关键词
    if not keywords:
        print("[INFO] 生成关键词...")
        keywords = generate_keywords(product_url, product_name)
    max_kw = config.get("max_search_keywords", 5)
    search_kws = keywords[:max_kw]
    print(f"[INFO] 关键词({len(search_kws)}): {search_kws}")

    # 2. 加载历史
    history = load_history()
    commented_mids = {str(h.get("mid", "")) for h in history}
    print(f"[INFO] 已评论 {len(commented_mids)} 条微博")

    # 3. 搜索（轻量化：只搜 2 个关键词，减少触发反爬）
    all_posts = []
    search_kws = search_kws[:2]  # 微博反爬严格，最多搜 2 个词
    for i, kw in enumerate(search_kws):
        if i > 0:
            delay = random.uniform(15, 25)  # 延长搜索间隔
            print(f"[INFO] 搜索间隔 {delay:.1f} 秒...")
            time.sleep(delay)
        posts = search_weibo(kw, cookie, xsrf)
        all_posts.extend(posts)

    print(f"[INFO] {len(search_kws)} 个关键词共搜到 {len(all_posts)} 条")

    # 去重
    seen_mids = set()
    unique_posts = []
    for p in all_posts:
        mid = p["mid"]
        if mid not in seen_mids:
            seen_mids.add(mid)
            unique_posts.append(p)
    print(f"[INFO] 去重后 {len(unique_posts)} 条")

    # 3.5 时间过滤
    max_age = config.get("max_article_age_days", 7)
    fresh_posts = filter_by_date(unique_posts, max_age)
    dropped = len(unique_posts) - len(fresh_posts)
    if dropped:
        print(f"[INFO] 过滤 {dropped} 条老旧微博（>{max_age}天），剩余 {len(fresh_posts)} 条")

    # 4. 过滤已评论
    new_posts = [p for p in fresh_posts if p["mid"] not in commented_mids]
    print(f"[INFO] 未评论 {len(new_posts)} 条")

    if not new_posts:
        return {"success": True, "total": 0, "comments": [], "message": "无新微博"}

    # 5. 批量生成评论
    if not dry_run and not has_comment_cookie:
        # 单 Cookie 模式需要冷却，双 Cookie 模式不需要
        cooldown = random.uniform(60, 120)
        print(f"[INFO] 搜索后冷却 {cooldown:.0f} 秒...")
        time.sleep(cooldown)

    candidates = new_posts[:max_comments]
    posts_for_llm = [{
        "mid": p["mid"],
        "text": p["text"][:500],
        "user": p["user"],
    } for p in candidates]

    print(f"[INFO] 批量生成 {len(posts_for_llm)} 条评论...")
    comments_data = generate_comments_batch(posts_for_llm, product_url, product_name)
    print(f"[INFO] 生成评论: {len(comments_data)} 条")

    # 6. 逐条发送
    comments_made = []
    for i, cd in enumerate(comments_data):
        if not check_rate_limit(history, config):
            break
        if i > 0 and not dry_run:
            anti_scrape_delay(config)

        result = post_comment(cd["mid"], cd["comment"], comment_cookie, xsrf, dry_run)
        if result["success"]:
            record = {
                "mid": cd["mid"],
                "comment": cd["comment"],
                "commented_at": datetime.now().isoformat(),
            }
            comments_made.append(record)
            if not dry_run:
                history.append(record)
                save_history(history)
        else:
            print(f"[WARN] 跳过 mid={cd['mid']}: {result.get('message')}")

    print(f"[INFO] 获客完成: {len(comments_made)} 条评论")
    return {"success": True, "total": len(comments_made), "comments": comments_made}


# ═══════════════════════════════════════════════════════
#  CLI
# ═══════════════════════════════════════════════════════

if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="微博评论区获客")
    parser.add_argument("--product-url", "-u", required=True, help="产品链接")
    parser.add_argument("--product-name", "-n", default="", help="产品名称")
    parser.add_argument("--keywords", "-k", default="", help="关键词（逗号分隔）")
    parser.add_argument("--max-comments", "-m", type=int, default=5)
    parser.add_argument("--dry-run", action="store_true", help="仅测试不评论")
    args = parser.parse_args()

    kw = [k.strip() for k in args.keywords.split(",") if k.strip()] if args.keywords else None
    result = acquire_comments(args.product_url, args.product_name, kw,
                              args.max_comments, args.dry_run)
    print(f"\n{'='*40}")
    print(f"共评论: {result['total']} 条")
    for c in result.get("comments", []):
        print(f"  mid={c['mid']} → {c['comment'][:40]}...")
