#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""用 302.ai 的 Suno 生成原创 instrumental BGM，下载进 input/bgm/。
读 .env 的 AI302_API_KEY。第三方异步接口，做了防御式解析（找不到字段会打印原始返回）。
用法: python3 gen_bgm.py [每个提示词生成几批=1]
"""
import os, sys, json, time, urllib.request

BASE = "https://api.302.ai"
BGM_DIR = os.path.join(os.path.dirname(__file__), "..", "input", "bgm")

PROMPTS = [  # 卡点/带货向的纯音乐风格
    "upbeat energetic electronic, punchy driving beat, trendy short-video background, instrumental",
    "catchy modern pop beat, bright and groovy, e-commerce promo, instrumental",
    "hype hip-hop trap beat, strong rhythm, social media hook, instrumental",
]

def key():
    if os.environ.get("AI302_API_KEY"): return os.environ["AI302_API_KEY"].strip()
    env = os.path.join(os.path.dirname(__file__), "..", ".env")
    if os.path.exists(env):
        for line in open(env, encoding="utf-8"):
            if line.strip().startswith("AI302_API_KEY"):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise SystemExit("❌ .env 里没有 AI302_API_KEY")

K = None
def _req(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
        headers={"Authorization": f"Bearer {K}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)

def find_urls(obj, acc):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in ("audio_url", "audioUrl") and isinstance(v, str) and v.startswith("http"):
                acc.append(v)
            else: find_urls(v, acc)
    elif isinstance(obj, list):
        for x in obj: find_urls(x, acc)
    return acc

def find_status(obj):
    s = set()
    def rec(o):
        if isinstance(o, dict):
            for k, v in o.items():
                if k == "status" and isinstance(v, str): s.add(v.upper())
                else: rec(v)
        elif isinstance(o, list):
            for x in o: rec(x)
    rec(obj); return s

def gen_one(tags, idx):
    body = {"prompt": "", "tags": tags, "title": f"bgm_{idx}", "make_instrumental": True, "mv": "chirp-v4"}
    r = _req("POST", "/suno/submit/music", body)
    print("  submit 返回:", json.dumps(r, ensure_ascii=False)[:200])
    d = r.get("data")
    tid = d if isinstance(d, str) else (isinstance(d, dict) and (d.get("task_id") or d.get("id"))) or r.get("task_id") or r.get("id")
    if not tid:
        print("  ⚠️ 没拿到 task_id，原始返回见上"); return []
    for _ in range(60):  # 轮询最多~2分钟
        time.sleep(3)
        f = _req("GET", f"/suno/fetch/{tid}")
        urls = find_urls(f, []); st = find_status(f)
        if urls and (st & {"SUCCESS", "COMPLETE", "COMPLETED"} or len(urls) >= 1 and "IN_PROGRESS" not in st and "PENDING" not in st and "SUBMITTED" not in st and "QUEUED" not in st):
            return list(dict.fromkeys(urls))
    print("  ⚠️ 轮询超时，最后返回:", json.dumps(f, ensure_ascii=False)[:200]); return list(dict.fromkeys(find_urls(f, [])))

def main():
    global K; K = key()
    os.makedirs(BGM_DIR, exist_ok=True)
    n = 0
    for i, tags in enumerate(PROMPTS, 1):
        print(f"[{i}/{len(PROMPTS)}] 生成: {tags}")
        try:
            urls = gen_one(tags, i)
        except Exception as e:
            print("  出错:", e); continue
        for j, u in enumerate(urls):
            out = os.path.join(BGM_DIR, f"ai_bgm_{i}_{j}.mp3")
            try:
                dreq = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0", "Accept": "*/*"})
                with urllib.request.urlopen(dreq, timeout=120) as r, open(out, "wb") as w:
                    w.write(r.read())
                n += 1; print("  ✅ 下载:", os.path.basename(out))
            except Exception as e:
                print("  下载失败:", e)
    print(f"\n🎵 完成，共下载 {n} 首 -> {BGM_DIR}")

if __name__ == "__main__":
    main()
