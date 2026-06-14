#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""素材预处理：算出每个片段的"可用区间[start,end]"，砍掉头尾留空/开头黑屏/开头杂乱。
- 口播段(is_speech)：按静音检测去头尾留空（可靠）
- 所有片段：去开头黑屏（可靠）
- 非口播：运动稳定点检测（启发式，可关）
- 兜底：额外跳过开头 N 秒
结果缓存。"""
import os, re, subprocess, tempfile, glob, hashlib

_CACHE = {}

# HDR(iPhone HLG/杜比视界) → SDR：用完整版ffmpeg(带zscale)转，每个素材只转一次并缓存
FULL_FFMPEG = os.path.join(os.path.dirname(__file__), "..", "bin", "ffmpeg")
SDR_DIR = os.path.join(os.path.dirname(__file__), "..", "work_sdr")

def is_hdr(clip):
    out = subprocess.run(["ffprobe","-v","error","-select_streams","v:0",
        "-show_entries","stream=color_transfer,color_primaries","-of","csv=p=0",clip],
        capture_output=True, text=True).stdout.lower()
    return ("arib-std-b67" in out) or ("smpte2084" in out) or ("bt2020" in out)

def sdr_version(clip):
    """HDR素材返回转好的SDR缓存版；SDR素材原样返回。"""
    try:
        if not os.path.exists(FULL_FFMPEG) or not is_hdr(clip):
            return clip
        os.makedirs(SDR_DIR, exist_ok=True)
        st = os.stat(clip)
        key = hashlib.md5(f"{os.path.abspath(clip)}:{st.st_mtime}:{st.st_size}".encode()).hexdigest()
        out = os.path.join(SDR_DIR, key + ".mp4")
        if os.path.exists(out):
            return out
        # 转换时直接缩到≤1920长边(成片1080够用)，像素少4倍→x86转码快很多；原子写入防半成品缓存
        chain = ("zscale=t=linear:npl=100,tonemap=hable:desat=0,zscale=t=bt709:m=bt709:p=bt709:r=tv,"
                 "format=yuv420p,scale=1920:1920:force_original_aspect_ratio=decrease:force_divisible_by=2")
        tmp = out + ".tmp.mp4"
        r = subprocess.run([FULL_FFMPEG,"-y","-loglevel","error","-i",clip,"-vf",chain,
            "-c:v","libx264","-preset","ultrafast","-crf","20","-c:a","aac","-ar","44100", tmp])
        if r.returncode == 0 and os.path.exists(tmp):
            os.replace(tmp, out); return out
        if os.path.exists(tmp): os.remove(tmp)
        return clip
    except Exception:
        return clip

def _dur(p):
    try: return float(subprocess.check_output(["ffprobe","-v","error","-show_entries",
        "format=duration","-of","csv=p=0",p]).decode().strip())
    except: return 0.0

def _run_stderr(cmd):
    return subprocess.run(cmd, capture_output=True, text=True).stderr

def silence_bounds(clip, dur, noise="-30dB", mind=0.3):
    """返回去掉头尾静音后的 (speech_start, speech_end)。"""
    err = _run_stderr(["ffmpeg","-hide_banner","-i",clip,"-af",
                       f"silencedetect=noise={noise}:d={mind}","-f","null","-"])
    starts = [float(x) for x in re.findall(r"silence_start:\s*([0-9.]+)", err)]
    ends   = [float(x) for x in re.findall(r"silence_end:\s*([0-9.]+)", err)]
    s, e = 0.0, dur
    # 开头静音
    if starts and starts[0] <= 0.15 and ends:
        s = ends[0]
    # 结尾静音(最后一个silence_start之后没有end，或end≈dur)
    if starts and (len(starts) > len(ends) or (ends and ends[-1] >= dur - 0.2)):
        if starts[-1] > s + 0.3:
            e = starts[-1]
    return max(0.0, s - 0.05), min(dur, e + 0.15)

def black_head(clip, dur):
    """开头黑屏的结束时间(没有则0)。"""
    err = _run_stderr(["ffmpeg","-hide_banner","-i",clip,"-vf",
                       "blackdetect=d=0.05:pix_th=0.10","-an","-f","null","-"])
    for m in re.finditer(r"black_start:\s*([0-9.]+)\s+black_end:\s*([0-9.]+)", err):
        bs, be = float(m.group(1)), float(m.group(2))
        if bs <= 0.15:
            return min(be, dur)
    return 0.0

def motion_stable_head(clip, scan=3.0, fps=5):
    """启发式：开头杂乱(放缩/晃)运动大、稳定后骤降，返回稳定点秒数(没明显则0)。"""
    try:
        import numpy as np
        from PIL import Image
    except Exception:
        return 0.0
    work = tempfile.mkdtemp()
    subprocess.run(["ffmpeg","-y","-loglevel","error","-t",f"{scan}","-i",clip,
                    "-vf",f"fps={fps},scale=160:-1,format=gray","-f","image2",
                    os.path.join(work,"f_%03d.png")], check=False)
    fs = sorted(glob.glob(os.path.join(work,"f_*.png")))
    if len(fs) < 6:
        return 0.0
    arr = [np.asarray(Image.open(f), dtype="float32") for f in fs]
    diffs = [float(np.abs(arr[i+1]-arr[i]).mean()) for i in range(len(arr)-1)]
    if not diffs:
        return 0.0
    peak = max(diffs[:max(2,fps)])  # 开头一秒的峰值
    if peak < 4:                    # 开头本来就稳，不动
        return 0.0
    thr = peak * 0.35
    need = int(fps*0.6)             # 连续0.6s低于阈值算稳定
    run = 0
    for i, d in enumerate(diffs):
        if d < thr:
            run += 1
            if run >= need:
                return max(0.0, (i - need + 1) / fps)
        else:
            run = 0
    return 0.0

def clean_range(clip, is_speech, pp):
    """pp = {enabled,silence,black,motion,skip}; 返回可用 (start,end)。带缓存。"""
    if not pp or not pp.get("enabled"):
        d = _dur(clip); return (0.0, d)
    key = (clip, os.path.getmtime(clip), is_speech, tuple(sorted(pp.items())))
    if key in _CACHE: return _CACHE[key]
    dur = _dur(clip); s, e = 0.0, dur
    if pp.get("black"):
        s = max(s, black_head(clip, dur))
    if is_speech and pp.get("silence"):
        ss, se = silence_bounds(clip, dur)
        s = max(s, ss); e = min(e, se)
    elif (not is_speech) and pp.get("motion"):
        s = max(s, motion_stable_head(clip))
    s += float(pp.get("skip", 0) or 0)
    if e - s < 0.5:           # 防过度裁剪
        s, e = 0.0, dur
    res = (round(s,2), round(e,2)); _CACHE[key] = res; return res
