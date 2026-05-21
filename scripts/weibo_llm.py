#!/usr/bin/env python3
"""
微博获客技能 - LLM API 封装
基于 csdn_llm.py，共用 DeepSeek API + 鲁棒 JSON 解析。
"""
import os, sys, json, re, requests
from typing import Optional, List, Dict

DEEPSEEK_API_URL = "https://api.deepseek.com/chat/completions"
DEEPSEEK_MODEL = "deepseek-v4-flash"

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
SKILL_DIR = os.path.dirname(SCRIPT_DIR)


def _resolve_api_key() -> str:
    key = os.environ.get("DEEPSEEK_API_KEY")
    if key:
        return key
    cfg = os.path.expanduser("~/.openclaw/openclaw.json")
    if os.path.exists(cfg):
        import json
        with open(cfg) as f:
            env = json.load(f).get("env", {})
            if isinstance(env, dict):
                key = env.get("DEEPSEEK_API_KEY", "")
                if key:
                    return key
    raise ValueError("DEEPSEEK_API_KEY not set")


def call_llm(prompt: str, system_prompt: Optional[str] = None,
             temperature: float = 0.7, max_tokens: int = 4000) -> str:
    api_key = _resolve_api_key()
    messages = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": prompt})
    payload = {"model": DEEPSEEK_MODEL, "messages": messages,
               "temperature": temperature, "max_tokens": max_tokens}
    try:
        resp = requests.post(DEEPSEEK_API_URL,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json=payload, timeout=120)
        resp.raise_for_status()
        return resp.json()["choices"][0]["message"]["content"]
    except Exception as e:
        print(f"[ERROR] LLM call failed: {e}")
        raise


def _parse_llm_json_array(raw: str) -> list:
    """鲁棒解析 LLM 返回的 JSON 数组（和 csdn_llm 同款逻辑）"""
    text = raw.strip()
    m = re.match(r'```(?:json)?\s*\n(.*?)\n```', text, re.DOTALL)
    if m:
        text = m.group(1).strip()
    try:
        data = json.loads(text)
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            for v in data.values():
                if isinstance(v, list):
                    return v
    except (json.JSONDecodeError, Exception):
        pass
    m = re.search(r'\[.*\]', text, re.DOTALL)
    if m:
        try:
            return json.loads(m.group())
        except (json.JSONDecodeError, Exception):
            pass
    print(f"[WARN] 无法解析 LLM 返回的 JSON: {raw[:200]}...")
    return []


def generate_keywords(product_url: str, product_name: str = "") -> List[str]:
    """根据产品信息生成微博搜索关键词"""
    sys_prompt = "你是关键词研究专家。根据产品信息生成适合微博搜索的中文关键词。覆盖产品类型、应用场景、行业痛点。输出JSON数组。"
    prompt = f"产品链接：{product_url}\n产品名称：{product_name or '未指定'}\n\n生成5-10个微博搜索关键词，中文。"
    try:
        resp = call_llm(prompt, sys_prompt, temperature=0.3, max_tokens=500)
        data = _parse_llm_json_array(resp)
        if data:
            return [str(k) for k in data if k][:8]
    except Exception:
        pass
    # fallback
    kw_path = os.path.join(SKILL_DIR, "config", "keywords.json")
    if os.path.exists(kw_path):
        with open(kw_path) as f:
            return json.load(f).get("seed_keywords", ["AI", "工具"])
    return ["AI", "工具", "效率", "自动化"]


def generate_comments_batch(posts: List[Dict], product_url: str,
                            product_name: str = "") -> List[Dict]:
    """
    批量生成微博评论（一次LLM调用）
    
    Args:
        posts: [{"mid": "微博mid", "text": "微博内容", "user": "用户名"}]
        product_url: 产品链接
        product_name: 产品名称
    Returns:
        [{"mid": "微博mid", "comment": "评论内容"}]
    """
    posts_text = "\n\n".join([
        f"--- 微博{i+1} ---\nID: {p.get('mid','')}\n用户: {p.get('user','')}\n内容: {p.get('text','')[:500]}"
        for i, p in enumerate(posts)
    ])

    sys_prompt = """你是微博真实活跃用户。
要求：
1. 每条评论 20-200 字
2. 与对应微博内容相关，像真人回复
3. 产品链接必须放在正文中间自然融入（不要单独一行，不要"点这里"）
4. 不同微博的评论要不同
5. 风格多样、口语化"""

    prompt = f"""请为以下{len(posts)}条微博生成评论。

产品链接（必须自然融入正文，不要单独放末尾）：
- 名称：{product_name or "产品"}
- 链接：{product_url}

微博列表：
{posts_text}

输出JSON数组：
[
  {{"mid": "微博mid", "comment": "评论内容（20-200字，产品链接自然融入正文中间）"}}
]
"""

    try:
        resp = call_llm(prompt, sys_prompt, temperature=0.8, max_tokens=8000)
        comments = _parse_llm_json_array(resp)
        print(f"[INFO] LLM 返回 {len(comments)} 条原始评论")

        # ── MID 匹配 ──
        valid_mids = {str(p["mid"]) for p in posts}
        result = []
        for c in comments:
            cmid = str(c.get("mid", ""))
            comment_text = c.get("comment", "")
            if cmid in valid_mids and len(comment_text) > 5:
                result.append(c)
            else:
                print(f"[WARN] 跳过评论: mid={cmid} match={'yes' if cmid in valid_mids else 'no'} len={len(comment_text)}")
        # 位置回退
        used_mids = {str(r["mid"]) for r in result}
        if len(result) < len(posts):
            for i, p in enumerate(posts):
                if str(p["mid"]) not in used_mids and i < len(comments):
                    c = comments[i]
                    if c.get("comment") and len(c.get("comment", "")) > 5:
                        c["mid"] = str(p["mid"])
                        result.append(c)
                        used_mids.add(str(p["mid"]))
        print(f"[INFO] 匹配后 {len(result)} 条有效评论")
        return result
    except Exception as e:
        print(f"[ERROR] Batch comment generation failed: {e}")
        return []
