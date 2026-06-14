#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""矩阵混剪工具 — Web 后端 (FastAPI)。生成→查看→改配方/重生成→(剪映导出)。"""
import os, sys, glob, json, shutil, tempfile, threading, traceback
from fastapi import FastAPI, UploadFile, File
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

sys.path.insert(0, os.path.dirname(__file__))
from matrix_gen import (make_recipe, render_recipe, list_clips, list_bgm, list_units,
                        recipe_similarity, max_sim, recipe_to_segments, render_segments)

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INPUT, OUTPUT, WEB = os.path.join(BASE,"input"), os.path.join(BASE,"output"), os.path.join(BASE,"web")
RECIPE_DIR = os.path.join(OUTPUT, "recipes")
CATS = {"hook":"开头","show":"展示","mid":"中部","end":"结尾","bgm":"bgm"}
for c in CATS.values(): os.makedirs(os.path.join(INPUT,c), exist_ok=True)
os.makedirs(RECIPE_DIR, exist_ok=True)

# 素材根目录可配置(本地/共享盘)，默认 input；素材不上公网
CONFIG_PATH = os.path.join(BASE, "config.json")
CONFIG = {"root": INPUT}
if os.path.exists(CONFIG_PATH):
    try: CONFIG.update(json.load(open(CONFIG_PATH, encoding="utf-8")))
    except: pass
def save_config(): json.dump(CONFIG, open(CONFIG_PATH,"w"), ensure_ascii=False)
def folder_of(cat):
    d = os.path.join(CONFIG["root"], CATS[cat]); os.makedirs(d, exist_ok=True); return d

def _env(k, default=""):
    if os.environ.get(k): return os.environ[k].strip()
    p = os.path.join(BASE, ".env")
    if os.path.exists(p):
        for line in open(p, encoding="utf-8"):
            if line.strip().startswith(k + "="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    return default

APP_PASSWORD = _env("APP_PASSWORD", "")   # 设了就要求登录(发公网必设)；空=本地免登录

app = FastAPI()

import base64
from starlette.responses import Response
@app.middleware("http")
async def _auth(request, call_next):
    if APP_PASSWORD:
        h = request.headers.get("authorization", "")
        ok = False
        if h.startswith("Basic "):
            try:
                _, _, pw = base64.b64decode(h[6:]).decode("utf-8").partition(":")
                ok = (pw == APP_PASSWORD)
            except Exception:
                ok = False
        if not ok:
            return Response("需要登录（用户名随便填，密码=口令）", status_code=401,
                            headers={"WWW-Authenticate": 'Basic realm="matrix-mix"'})
    return await call_next(request)

JOB = {"running": False, "done": 0, "total": 0, "items": [], "error": None}
GEN_OPTS = {"kapoint": True, "threshold": 0.6, "captions": True,
            "orient": "vertical", "strength": "medium", "mid_min": 1, "mid_max": 6,
            "pp": {"enabled": True, "silence": True, "black": True, "motion": False, "skip": 0.0}}
SIZES = {"vertical": (1080, 1920), "horizontal": (1920, 1080)}
def cur_size(): return SIZES.get(GEN_OPTS["orient"], (1080, 1920))
REPORT = {}

def clips(cat):  # 中部/bgm 的文件
    d = folder_of(cat)
    return list_bgm(d) if cat == "bgm" else list_clips(d)

def units(cat):  # 开头/结尾的"单元"
    return list_units(folder_of(cat))

def unit_by_name(cat, name):
    for u in units(cat):
        if u["name"] == name: return u
    return None

def all_inputs():
    return units("hook"), clips("mid"), units("end"), clips("bgm"), clips("show")

def recipe_view(r):
    bn = os.path.basename
    return {"hook": r["hook"]["name"], "hook_clips": [bn(c) for c in r["hook"]["clips"]],
            "show": [bn(s["path"]) for s in r.get("show", [])],
            "mids": [{"name": bn(m["path"]), "start": m["start"], "len": m["len"]} for m in r["mids"]],
            "ending": r["ending"]["name"], "ending_clips": [bn(c) for c in r["ending"]["clips"]],
            "bgm": bn(r["bgm"]) if r.get("bgm") else None,
            "kapoint": r.get("kapoint", False), "params": r["params"]}

def view_recipe(v):
    hook = unit_by_name("hook", v["hook"]) or {"name": v["hook"], "clips": []}
    ending = unit_by_name("end", v["ending"]) or {"name": v["ending"], "clips": []}
    mids = [{"path": os.path.join(folder_of("mid"), m["name"]), "start": float(m["start"]), "len": float(m["len"])} for m in v["mids"]]
    return {"hook": hook, "mids": mids, "ending": ending,
            "bgm": os.path.join(folder_of("bgm"), v["bgm"]) if v.get("bgm") else None,
            "kapoint": v.get("kapoint", False), "params": v["params"]}

def save_recipe(idx, r):
    json.dump(r, open(os.path.join(RECIPE_DIR, f"matrix_{idx:02d}.json"),"w"), ensure_ascii=False, indent=2)

def load_recipe(idx):
    p = os.path.join(RECIPE_DIR, f"matrix_{idx:02d}.json")
    return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else None

def render_idx(idx, recipe):
    work = tempfile.mkdtemp(prefix=f"mx{idx}_")
    try: render_recipe(idx, recipe, OUTPUT, work, captions=GEN_OPTS["captions"], size=cur_size(), pp=GEN_OPTS["pp"])
    finally: shutil.rmtree(work, ignore_errors=True)

@app.get("/", response_class=HTMLResponse)
def index(): return open(os.path.join(WEB,"index.html"), encoding="utf-8").read()

@app.get("/api/materials")
def materials():
    return {"hook": [u["name"] for u in units("hook")],
            "show": [os.path.basename(p) for p in clips("show")],
            "mid":  [os.path.basename(p) for p in clips("mid")],
            "end":  [u["name"] for u in units("end")],
            "bgm":  [os.path.basename(p) for p in clips("bgm")]}

@app.get("/api/config")
def get_config():
    return {"root": CONFIG["root"]}

SHARE = bool(APP_PASSWORD)  # 设了口令=分享模式：藏文件夹/浏览，编导只能上传

@app.get("/api/mode")
def mode(): return {"share": SHARE}

@app.get("/api/browse")
def browse(path: str = ""):
    """列出服务端某目录下的子文件夹（仅本地自用；分享模式禁用，防泄露服务器文件）。"""
    if SHARE:
        return JSONResponse({"error": "分享模式已禁用文件夹浏览"}, status_code=403)
    path = os.path.abspath(path) if path else os.path.expanduser("~")
    if not os.path.isdir(path): path = os.path.expanduser("~")
    try:
        dirs = sorted([d for d in os.listdir(path)
                       if os.path.isdir(os.path.join(path, d)) and not d.startswith(".")])
    except PermissionError:
        dirs = []
    has_cats = all(os.path.isdir(os.path.join(path, c)) for c in ["开头","中部","结尾"])
    return {"path": path, "parent": os.path.dirname(path), "dirs": dirs, "has_cats": has_cats}

@app.post("/api/config")
def set_config(payload: dict):
    if SHARE:
        return JSONResponse({"error": "分享模式不可改素材目录"}, status_code=403)
    root = (payload.get("root") or "").strip()
    if not root or not os.path.isdir(root):
        return JSONResponse({"error": f"目录不存在: {root}"}, status_code=400)
    CONFIG["root"] = root; save_config()
    return {"ok": True, "root": root}

@app.post("/api/upload/{key}")
async def upload(key: str, files: list[UploadFile] = File(...)):
    folder = folder_of(key); n=0
    for f in files:
        with open(os.path.join(folder, os.path.basename(f.filename)),"wb") as w:
            shutil.copyfileobj(f.file, w)
        n+=1
    return {"uploaded": n}

@app.post("/api/clear/{key}")
def clear(key: str):
    folder = folder_of(key)
    for p in glob.glob(os.path.join(folder, "*")):
        if os.path.isdir(p): shutil.rmtree(p, ignore_errors=True)
        else: os.remove(p)
    return {"ok": True}

# 整文件夹上传 → 按子文件夹名自动归类(开头/中部/结尾/bgm)，保留多片单元的子文件夹结构
ALIAS = {"开头":"开头","钩子":"开头","hook":"开头","片头":"开头",
         "展示":"展示","展示素材":"展示","showcase":"展示","show":"展示","快切":"展示",
         "中部":"中部","中间":"中部","空镜":"中部","mid":"中部","middle":"中部","素材":"中部",
         "结尾":"结尾","cta":"结尾","end":"结尾","ending":"结尾","片尾":"结尾",
         "bgm":"bgm","音乐":"bgm","背景音乐":"bgm","music":"bgm"}
VID = (".mp4",".mov",".m4v",".MP4",".MOV"); AUD = (".mp3",".m4a",".wav",".aac",".MP3")

def _clear_cat_dir(cat):
    d = os.path.join(CONFIG["root"], cat)
    for p in glob.glob(os.path.join(d, "*")):
        if os.path.isdir(p): shutil.rmtree(p, ignore_errors=True)
        else: os.remove(p)

@app.post("/api/upload_folder")
async def upload_folder(files: list[UploadFile] = File(...)):
    counts = {"开头":0,"展示":0,"中部":0,"结尾":0,"bgm":0,"未识别":0}
    cleared = set()   # 每个类别首次写入前先清空(同类替换；不动本次没上传的类别)
    for f in files:
        rel = (f.filename or "").replace("\\","/")
        name = os.path.basename(rel)
        if not name or name.startswith(".") or not rel.lower().endswith(VID+AUD):
            continue
        parts = [p for p in rel.split("/") if p]
        cat = None; idx = -1
        for i, p in enumerate(parts[:-1]):
            if p.lower() in ALIAS or p in ALIAS:
                cat = ALIAS.get(p, ALIAS.get(p.lower())); idx = i; break
        if not cat:
            counts["未识别"] += 1; continue
        if cat not in cleared:                   # 同类替换：首次写入前清空该类
            _clear_cat_dir(cat); cleared.add(cat)
        sub = parts[idx+1:]                      # 类别名之后的子路径(含多片钩子的子文件夹)
        dst = os.path.join(CONFIG["root"], cat, *sub)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(dst, "wb") as w:
            shutil.copyfileobj(f.file, w)
        counts[cat] += 1
    return counts

def _run_job(count):
    try:
        hooks, mids, ends, bgms, shows = all_inputs()
        if not (hooks and mids and ends):
            JOB["error"]="开头/中部/结尾 都要有素材"; return
        for p in glob.glob(os.path.join(OUTPUT,"*.mp4")): os.remove(p)
        for p in glob.glob(os.path.join(RECIPE_DIR,"*.json")): os.remove(p)
        JOB.update({"total":count,"done":0,"items":[],"error":None})
        thr = GEN_OPTS["threshold"]; accepted = []
        for i in range(1, count+1):
            best, bests = None, 1.1
            for _ in range(40):  # 拒绝采样：尽量找与已生成差异够大的组合
                r = make_recipe(hooks, mids, ends, bgms, show_clips=shows, kapoint=GEN_OPTS["kapoint"],
                                mid_min=GEN_OPTS["mid_min"], mid_max=GEN_OPTS["mid_max"], strength=GEN_OPTS["strength"], pp=GEN_OPTS["pp"])
                ms = max_sim(r, accepted)
                if ms <= thr: best, bests = r, ms; break
                if ms < bests: best, bests = r, ms
            accepted.append(best)
            render_idx(i, best)
            JOB["items"].append(f"matrix_{i:02d}.mp4"); JOB["done"]=i
        # 批内相似度报告
        mx, over = 0.0, []
        for a in range(len(accepted)):
            for b in range(a+1, len(accepted)):
                sim = recipe_similarity(accepted[a], accepted[b])
                mx = max(mx, sim)
                if sim > thr: over.append({"a": a+1, "b": b+1, "sim": sim})
        REPORT.clear()
        REPORT.update({"threshold": thr, "max_sim": round(mx,3), "over": sorted(over,key=lambda x:-x["sim"]), "count": len(accepted)})
    except Exception:
        JOB["error"]=traceback.format_exc()
    finally:
        JOB["running"]=False

@app.post("/api/generate")
def generate(payload: dict):
    if JOB["running"]: return JSONResponse({"error":"正在生成中"}, status_code=409)
    count=int(payload.get("count",10))
    GEN_OPTS["kapoint"]=bool(payload.get("kapoint", True))
    GEN_OPTS["threshold"]=float(payload.get("threshold", 0.6))
    GEN_OPTS["captions"]=bool(payload.get("captions", True))
    GEN_OPTS["orient"]=payload.get("orient", "vertical")
    GEN_OPTS["strength"]=payload.get("strength", "medium")
    GEN_OPTS["mid_min"]=int(payload.get("mid_min", 1))
    GEN_OPTS["mid_max"]=int(payload.get("mid_max", 6))
    if isinstance(payload.get("pp"), dict):
        GEN_OPTS["pp"].update(payload["pp"])
    JOB.update({"running":True,"done":0,"total":count,"items":[],"error":None})
    threading.Thread(target=_run_job,args=(count,),daemon=True).start()
    return {"started":True}

@app.get("/api/status")
def status(): return JOB

@app.get("/api/report")
def report(): return REPORT

@app.get("/api/recipe/{idx}")
def get_recipe(idx: int):
    r = load_recipe(idx)
    return recipe_view(r) if r else JSONResponse({"error":"无配方"},status_code=404)

@app.post("/api/regenerate/{idx}")
def regenerate(idx: int):
    hooks, mids, ends, bgms, shows = all_inputs()
    if not (hooks and mids and ends): return JSONResponse({"error":"素材不足"},status_code=400)
    try:
        render_idx(idx, make_recipe(hooks, mids, ends, bgms, show_clips=shows, kapoint=GEN_OPTS["kapoint"],
                                    mid_min=GEN_OPTS["mid_min"], mid_max=GEN_OPTS["mid_max"], strength=GEN_OPTS["strength"], pp=GEN_OPTS["pp"]))
    except Exception:
        return JSONResponse({"error":traceback.format_exc()}, status_code=500)
    return {"ok":True, "file":f"matrix_{idx:02d}.mp4"}

@app.post("/api/update/{idx}")
def update(idx: int, view: dict):
    try:
        render_idx(idx, view_recipe(view))
    except Exception:
        return JSONResponse({"error":traceback.format_exc()}, status_code=500)
    return {"ok":True, "file":f"matrix_{idx:02d}.mp4"}

# ---- 段级编辑 ----
ROLE_FOLDER = {"hook":"开头","show":"展示","mid":"中部","ending":"结尾"}
def _role_base(role): return os.path.join(CONFIG["root"], ROLE_FOLDER[role])
def role_clips(role):
    base = _role_base(role); res = []
    for root, _, files in os.walk(base):
        for f in files:
            if f.lower().endswith((".mp4",".mov",".m4v")) and not f.startswith("."):
                res.append(os.path.relpath(os.path.join(root, f), base))
    return sorted(res)
def role_path(role, rel): return os.path.join(_role_base(role), rel)
def _rel(role, path):
    try: return os.path.relpath(path, _role_base(role))
    except: return os.path.basename(path)

@app.get("/api/segments/{idx}")
def get_segments(idx: int):
    r = load_recipe(idx)
    if not r: return JSONResponse({"error":"无配方"}, status_code=404)
    src = r["_segments"] if r.get("_segments") else recipe_to_segments(r, GEN_OPTS["pp"])
    segs = [{"role":s["role"], "name":_rel(s["role"], s["path"]),
             "start":s["start"], "len":s["len"], "mute":s.get("mute", s["role"]=="show")} for s in src]
    avail = {role: role_clips(role) for role in ROLE_FOLDER}
    return {"segments": segs, "available": avail, "head": r.get("_head", 0), "tail": r.get("_tail", 0)}

@app.post("/api/render_segments/{idx}")
def render_segments_ep(idx: int, payload: dict):
    r = load_recipe(idx)
    if not r: return JSONResponse({"error":"无配方"}, status_code=404)
    segs = [{"role":s["role"], "path":role_path(s["role"], s["name"]),
             "start":float(s["start"]), "len":float(s["len"]), "mute":bool(s.get("mute", False))}
            for s in payload.get("segments", []) if s.get("name")]
    if not segs: return JSONResponse({"error":"至少留一段"}, status_code=400)
    head = float(payload.get("head", 0)); tail = float(payload.get("tail", 0))
    work = tempfile.mkdtemp(prefix=f"seg{idx}_")
    try:
        render_segments(idx, segs, r["params"], r.get("bgm"), OUTPUT, work, size=cur_size(), head=head, tail=tail)
    except Exception:
        return JSONResponse({"error": traceback.format_exc()}, status_code=500)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    r["_segments"] = segs; r["_head"] = head; r["_tail"] = tail; save_recipe(idx, r)
    return {"ok": True, "file": f"matrix_{idx:02d}.mp4"}

app.mount("/output", StaticFiles(directory=OUTPUT), name="output")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
