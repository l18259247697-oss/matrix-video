#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
矩阵视频生成引擎 — 单元/组模型
开头/结尾 = "单元"：松散单文件=单片单元；子文件夹=多片单元(按文件名顺序连播)。
中部 = 松散片段，随机取 1~6 段乱序。
recipe = {hook:{name,clips[]}, mids:[{path,start,len}], ending:{name,clips[]}, bgm, kapoint, params}
"""
import os, sys, glob, json, random, subprocess, tempfile, shutil

W, H, FPS = 1080, 1920, 30
VID_EXT = (".mp4", ".mov", ".m4v", ".MP4", ".MOV")
AUD_EXT = (".mp3", ".m4a", ".wav", ".aac")

def list_clips(d):
    return sorted([p for p in glob.glob(os.path.join(d, "*")) if p.endswith(VID_EXT)])

def list_bgm(d):
    return sorted([p for p in glob.glob(os.path.join(d, "*")) if p.lower().endswith(AUD_EXT)])

def list_units(d):
    """开头/结尾的"单元"列表。单文件=单片单元；子文件夹=多片单元(按名排序)。"""
    units = []
    if not os.path.isdir(d):
        return units
    for name in sorted(os.listdir(d)):
        if name.startswith("."): continue
        p = os.path.join(d, name)
        if os.path.isdir(p):
            cs = list_clips(p)
            if cs: units.append({"name": name, "clips": cs})
        elif name.endswith(VID_EXT):
            units.append({"name": name, "clips": [p]})
    return units

def dur(path):
    try:
        return float(subprocess.check_output(
            ["ffprobe","-v","error","-show_entries","format=duration","-of","csv=p=0",path]).decode().strip())
    except: return 0.0

def has_audio(path):
    out = subprocess.run(["ffprobe","-v","error","-select_streams","a","-show_entries","stream=index",
                          "-of","csv=p=0",path], capture_output=True, text=True).stdout.strip()
    return bool(out)

# ---------- 节拍(卡点) ----------
_BEATS = {}
def beat_grid(bgm, upto=60.0):
    if bgm in _BEATS: return _BEATS[bgm]
    try:
        import librosa
        y, sr = librosa.load(bgm, sr=22050, mono=True, duration=40)
        _, frames = librosa.beat.beat_track(y=y, sr=sr)
        times = list(librosa.frames_to_time(frames, sr=sr))
        if len(times) < 2: raise ValueError
        diffs = [times[i+1]-times[i] for i in range(len(times)-1)]
        P = float(sorted(diffs)[len(diffs)//2]); grid = list(times)
        while grid[-1] < upto: grid.append(grid[-1] + P)
    except Exception:
        P = 0.5; grid = [i*P for i in range(int(upto/P)+1)]
    _BEATS[bgm] = (grid, P); return grid, P

# ---------- 配方 ----------
DEDUP = {  # 去重强度档 → 各变化幅度。hue=0(不旋转色相,防偏色)；调色极轻；主要靠变速+缩放+组合差异+MD5
    "light":  {"spd":0.03, "c":0.015, "b":0.010, "s":0.02, "hue":0, "z":1.02},
    "medium": {"spd":0.06, "c":0.025, "b":0.015, "s":0.03, "hue":0, "z":1.04},
    "strong": {"spd":0.10, "c":0.040, "b":0.025, "s":0.05, "hue":0, "z":1.07},
}

def make_recipe(hook_units, mid_clips, end_units, bgms, show_clips=None, kapoint=True, mid_min=1, mid_max=6, strength="medium", pp=None):
    import preprocess
    hook = random.choice(hook_units)
    ending = random.choice(end_units)
    bgm = random.choice(bgms) if bgms else None
    use_kp = bool(kapoint and bgm)
    hook_dur = sum((lambda r: r[1]-r[0])(preprocess.clean_range(c, True, pp)) for c in hook["clips"])

    # 展示快切：开头之后插一段展示素材的快速快切(每刀短、卡点时≈1拍)
    show = []; show_clips = show_clips or []
    if show_clips:
        ks = random.randint(min(4, len(show_clips)), min(8, len(show_clips)))
        slen = (beat_grid(bgm)[1] if use_kp else 0.6)
        slen = round(min(max(0.4, slen), 1.0), 2)
        for s in random.sample(show_clips, ks):
            cs, ce = preprocess.clean_range(s, False, pp); avail = max(0, ce - cs - slen)
            show.append({"path": s, "start": round(cs + random.uniform(0, avail), 2), "len": slen})
    show_total = sum(x["len"] for x in show)

    k = random.randint(mid_min, mid_max)
    chosen = random.sample(mid_clips, min(k, len(mid_clips))); random.shuffle(chosen)
    mids = []
    if use_kp:
        grid, P = beat_grid(bgm); pos = hook_dur + show_total
        for m in chosen:
            cand = [b for b in grid if b >= pos + 2.0]; target = pos + 3.2
            b = min(cand, key=lambda x: abs(x-target)) if cand else pos + 3.0
            if b - pos > 4.5: b = pos + max(P, round(3.2/P)*P)
            length = round(b - pos, 2)
            cs, ce = preprocess.clean_range(m, False, pp); avail = max(0, ce - cs - length)
            mids.append({"path": m, "start": round(cs + random.uniform(0, avail), 2), "len": length}); pos = b
    else:
        for m in chosen:
            cs, ce = preprocess.clean_range(m, False, pp)
            seglen = round(min(random.uniform(2.5, 4.0), max(1.0, ce - cs)), 2)
            avail = max(0, ce - cs - seglen)
            mids.append({"path": m, "start": round(cs + random.uniform(0, avail), 2), "len": seglen})

    r = DEDUP.get(strength, DEDUP["medium"])
    return {"hook": hook, "show": show, "mids": mids, "ending": ending, "bgm": bgm, "kapoint": use_kp, "strength": strength,
            "params": {"spd": 1.0 if use_kp else round(1+random.uniform(-r["spd"], r["spd"]),3),
                       "c": round(1+random.uniform(-r["c"], r["c"]),3), "b": round(random.uniform(-r["b"], r["b"]),3),
                       "s": round(1+random.uniform(-r["s"], r["s"]),3), "hue": round(random.uniform(-r["hue"], r["hue"]),1),
                       "z": round(random.uniform(1.0, r["z"]),3)}}

def recipe_similarity(a, b):
    s = 0.0
    s += 0.25 if a["hook"]["name"] == b["hook"]["name"] else 0.0
    s += 0.15 if a["ending"]["name"] == b["ending"]["name"] else 0.0
    A = set(m["path"] for m in a["mids"]); B = set(m["path"] for m in b["mids"])
    s += 0.45 * (len(A & B)/len(A | B) if (A | B) else 0)
    n = min(len(a["mids"]), len(b["mids"]))
    same = sum(1 for i in range(n) if a["mids"][i]["path"] == b["mids"][i]["path"])
    s += 0.15 * (same/max(len(a["mids"]), len(b["mids"])) if a["mids"] and b["mids"] else 0)
    return round(s, 3)

def max_sim(r, others):
    return max((recipe_similarity(r, o) for o in others), default=0.0)

# ---------- 渲染 ----------
def _norm(src, tmp, mute, start=None, length=None, w=W, h=H):
    if not mute and not has_audio(src): mute = True
    cmd = ["ffmpeg","-y","-loglevel","error"]
    if start is not None: cmd += ["-ss", f"{start:.2f}"]
    if length is not None: cmd += ["-t", f"{length:.2f}"]
    cmd += ["-i", src]
    vf = f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},fps={FPS},setsar=1,format=yuv420p"
    if mute:
        cmd += ["-f","lavfi","-t",f"{length or dur(src) or 4:.2f}","-i","anullsrc=r=44100:cl=stereo",
                "-map","0:v","-map","1:a","-vf",vf]
    else:
        cmd += ["-vf",vf,"-af","aresample=async=1:first_pts=0"]   # 锁A/V同步，防裁剪+拼接漂移
    cmd += ["-r",str(FPS),"-c:v","libx264","-preset","veryfast","-crf","20",
            "-c:a","aac","-ar","44100","-ac","2","-avoid_negative_ts","make_zero","-shortest", tmp]
    subprocess.run(cmd, check=True)

def render_recipe(idx, recipe, outdir, workdir, captions=False, size=(W, H), pp=None):
    import preprocess
    w, h = size
    has_bgm = bool(recipe.get("bgm") and has_audio(recipe["bgm"]))
    segs = []
    hook_clips = recipe["hook"]["clips"]; end_clips = recipe["ending"]["clips"]
    hook_played, end_played = [], []
    # 开头(多片连播,留原声; 预处理裁掉头尾留空/黑屏)
    for i, c in enumerate(hook_clips):
        cs, ce = preprocess.clean_range(c, True, pp)
        sp = os.path.join(workdir, f"seg_h{i}.mp4"); _norm(preprocess.sdr_version(c), sp, mute=False, start=cs, length=ce-cs, w=w, h=h)
        segs.append(sp); hook_played.append(ce - cs)
    # 展示快切(静音 montage，开头之后、中部之前)
    for j, s in enumerate(recipe.get("show", [])):
        sp = os.path.join(workdir, f"seg_s{j}.mp4")
        _norm(preprocess.sdr_version(s["path"]), sp, mute=True, start=s["start"], length=s["len"], w=w, h=h); segs.append(sp)
    # 中部(不消音,随机片段; make_recipe 已把窗口限定在可用区间内)
    for j, m in enumerate(recipe["mids"]):
        sp = os.path.join(workdir, f"seg_m{j}.mp4")
        _norm(preprocess.sdr_version(m["path"]), sp, mute=False, start=m["start"], length=m["len"], w=w, h=h); segs.append(sp)  # 中部不消音
    # 结尾(多片连播,留原声; 预处理裁剪)
    for i, c in enumerate(end_clips):
        cs, ce = preprocess.clean_range(c, True, pp)
        sp = os.path.join(workdir, f"seg_e{i}.mp4"); _norm(preprocess.sdr_version(c), sp, mute=False, start=cs, length=ce-cs, w=w, h=h)
        segs.append(sp); end_played.append(ce - cs)

    # concat 滤镜一次性合成(统一时钟，根治 A/V 漂移)；所有段已归一化为同 wxh/fps/aac
    p = recipe["params"]; N = len(segs)
    out = os.path.join(outdir, f"matrix_{idx:02d}.mp4")
    cmd = ["ffmpeg", "-y", "-loglevel", "error"]
    for s in segs: cmd += ["-i", s]
    if has_bgm: cmd += ["-stream_loop", "-1", "-i", recipe["bgm"]]
    cat_in = "".join(f"[{i}:v][{i}:a]" for i in range(N))
    fc = (f"{cat_in}concat=n={N}:v=1:a=1[cv][ca];"
          f"[cv]setpts=PTS/{p['spd']},eq=contrast={p['c']}:brightness={p['b']}:saturation={p['s']},"
          f"hue=h={p['hue']},crop=iw/{p['z']}:ih/{p['z']}:(iw-iw/{p['z']})/2:(ih-ih/{p['z']})/2,"
          f"scale={w}:{h},setsar=1[v];")
    if has_bgm:
        fc += f"[ca]atempo={p['spd']}[a0];[{N}:a]volume=0.6[bg];[a0][bg]amix=inputs=2:duration=first:dropout_transition=0[a]"
    else:
        fc += f"[ca]atempo={p['spd']}[a]"
    cmd += ["-filter_complex", fc, "-map", "[v]", "-map", "[a]",
            "-map_metadata", "-1", "-metadata", f"comment=mx{random.randint(10000,99999)}",
            "-t", "30", "-r", str(FPS), "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-c:a", "aac", "-ar", "44100", out]
    subprocess.run(cmd, check=True)

    # 字幕：开头/结尾各片转录,按concat累计偏移
    if captions:
        try:
            from captions import transcribe_clip, render_caption_pngs, burn
            spd = p["spd"]; items = []
            off = 0.0
            for c, pl in zip(hook_clips, hook_played):
                txt = " ".join(s["text"] for s in transcribe_clip(c)).strip()
                if txt: items.append({"text": txt, "start": off/spd, "end": (off+pl)/spd})
                off += pl
            off += sum(x["len"] for x in recipe.get("show", []))  # 跳过展示快切
            off += sum(m["len"] for m in recipe["mids"])  # 跳过中部
            for c, pl in zip(end_clips, end_played):
                txt = " ".join(s["text"] for s in transcribe_clip(c)).strip()
                if txt: items.append({"text": txt, "start": off/spd, "end": (off+pl)/spd})
                off += pl
            caps = render_caption_pngs(items, os.path.join(workdir, "caps"), w, h)
            tmp = out + ".cap.mp4"; burn(out, caps, tmp); os.replace(tmp, out)
            recipe["_captions"] = items
        except Exception as e:
            print("  字幕跳过:", e)

    os.makedirs(os.path.join(outdir, "recipes"), exist_ok=True)
    with open(os.path.join(outdir, "recipes", f"matrix_{idx:02d}.json"), "w", encoding="utf-8") as f:
        json.dump(recipe, f, ensure_ascii=False, indent=2)
    return out

def recipe_to_segments(recipe, pp=None):
    """把配方摊平成可编辑的片段列表：每段 {role,path,start,len,mute}。"""
    import preprocess
    segs = []
    for c in recipe["hook"]["clips"]:
        cs, ce = preprocess.clean_range(c, True, pp)
        segs.append({"role":"hook","path":c,"start":round(cs,2),"len":round(ce-cs,2),"mute":False})
    for s in recipe.get("show", []):
        segs.append({"role":"show","path":s["path"],"start":s["start"],"len":s["len"],"mute":True})
    for m in recipe["mids"]:
        segs.append({"role":"mid","path":m["path"],"start":m["start"],"len":m["len"],"mute":False})
    for c in recipe["ending"]["clips"]:
        cs, ce = preprocess.clean_range(c, True, pp)
        segs.append({"role":"ending","path":c,"start":round(cs,2),"len":round(ce-cs,2),"mute":False})
    return segs

def render_segments(idx, segments, params, bgm, outdir, workdir, size=(W, H), head=0.0, tail=0.0):
    """按显式片段列表渲染(段级编辑用)。整条可裁头尾。不自动加字幕。"""
    import preprocess
    w, h = size
    has_bgm = bool(bgm and has_audio(bgm))
    segs = []
    for i, sg in enumerate(segments):
        sp = os.path.join(workdir, f"seg_{i}.mp4")
        _norm(preprocess.sdr_version(sg["path"]), sp, mute=bool(sg.get("mute", False)),
              start=float(sg["start"]), length=float(sg["len"]), w=w, h=h)
        segs.append(sp)
    if not segs: raise ValueError("无片段")
    p = params; N = len(segs); spd = p["spd"]
    sum_len = sum(float(s["len"]) for s in segments)
    final = sum_len / spd
    endt = max(0.3, final - float(tail or 0)); head = float(head or 0)
    out = os.path.join(outdir, f"matrix_{idx:02d}.mp4")
    cmd = ["ffmpeg","-y","-loglevel","error"]
    for s in segs: cmd += ["-i", s]
    if has_bgm: cmd += ["-stream_loop","-1","-i",bgm]
    cat_in = "".join(f"[{i}:v][{i}:a]" for i in range(N))
    fc = (f"{cat_in}concat=n={N}:v=1:a=1[cv][ca];"
          f"[cv]setpts=PTS/{spd},eq=contrast={p['c']}:brightness={p['b']}:saturation={p['s']},"
          f"hue=h={p['hue']},crop=iw/{p['z']}:ih/{p['z']}:(iw-iw/{p['z']})/2:(ih-ih/{p['z']})/2,"
          f"scale={w}:{h},setsar=1[vt];")
    if has_bgm:
        fc += f"[ca]atempo={spd}[a0];[{N}:a]volume=0.6[bg];[a0][bg]amix=inputs=2:duration=first:dropout_transition=0[at];"
    else:
        fc += f"[ca]atempo={spd}[at];"
    fc += (f"[vt]trim=start={head}:end={endt},setpts=PTS-STARTPTS[v];"
           f"[at]atrim=start={head}:end={endt},asetpts=PTS-STARTPTS[a]")
    cmd += ["-filter_complex", fc, "-map","[v]","-map","[a]",
            "-map_metadata","-1","-metadata",f"comment=mx{random.randint(10000,99999)}",
            "-r",str(FPS),"-c:v","libx264","-preset","veryfast","-crf","20","-c:a","aac","-ar","44100", out]
    subprocess.run(cmd, check=True)
    return out

def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 10
    root = sys.argv[2] if len(sys.argv) > 2 else "input"
    outdir = sys.argv[3] if len(sys.argv) > 3 else "output"
    os.makedirs(outdir, exist_ok=True)
    hu = list_units(os.path.join(root,"开头")); mc = list_clips(os.path.join(root,"中部"))
    eu = list_units(os.path.join(root,"结尾")); bg = list_bgm(os.path.join(root,"bgm"))
    print(f"开头单元{len(hu)} 中部片段{len(mc)} 结尾单元{len(eu)} BGM{len(bg)}")
    assert hu and mc and eu, "开头/中部/结尾 不能为空"
    for i in range(1, n+1):
        work = tempfile.mkdtemp(prefix=f"mx{i}_")
        try:
            r = make_recipe(hu, mc, eu, bg)
            render_recipe(i, r, outdir, work)
            print(f"  ✅ matrix_{i:02d}.mp4 开头={r['hook']['name']}({len(r['hook']['clips'])}片) 中部×{len(r['mids'])} 结尾={r['ending']['name']}")
        finally:
            shutil.rmtree(work, ignore_errors=True)
    print(f"\n🎉 完成 {n} 条 -> {outdir}/")

if __name__ == "__main__":
    main()
