#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""字幕模块：转录口播(FunASR,缓存) + 渲染基础字幕PNG + 烧录。
口播段(开头/结尾)才转录上字幕；中部无人声不上。字幕文本也留存，供日后导出剪映套花字。"""
import os, re, json, subprocess, warnings, tempfile
warnings.filterwarnings("ignore")
from PIL import Image, ImageDraw, ImageFont

FONT = "/System/Library/Fonts/Hiragino Sans GB.ttc"; FIDX = 2
YELLOW=(255,210,0,255); WHITE=(255,255,255,255); OUT=(0,0,0,255)
KW = [r"[A-Za-z][A-Za-z0-9\.\-]*", r"\d+(?:\.\d+)?%?", r"百分之[零一二三四五六七八九十百千万两]+",
      r"[零一二三四五六七八九十百千万两]+倍", r"[零一二三四五六七八九]{2,}年"]

_MODEL=None; _CACHE={}
def _model():
    global _MODEL
    if _MODEL is None:
        from funasr import AutoModel
        _MODEL=AutoModel(model="paraformer-zh",vad_model="fsmn-vad",punc_model="ct-punc",
                         disable_update=True,log_level="ERROR")
    return _MODEL

def _ffdur(p):
    try: return float(subprocess.check_output(["ffprobe","-v","error","-show_entries",
        "format=duration","-of","csv=p=0",p]).decode().strip())
    except: return 0.0

def _dashscope_key():
    if os.environ.get("DASHSCOPE_API_KEY"): return os.environ["DASHSCOPE_API_KEY"].strip()
    env=os.path.join(os.path.dirname(__file__),"..",".env")
    if os.path.exists(env):
        for line in open(env,encoding="utf-8"):
            if line.strip().startswith("DASHSCOPE_API_KEY"):
                return line.split("=",1)[1].strip().strip('"').strip("'")
    return None

def _hotwords():
    """纠错词表(错词=正确词)，转录后替换，相当于热词。"""
    f=os.path.join(os.path.dirname(__file__),"..","hotwords.txt"); pairs=[]
    if os.path.exists(f):
        for line in open(f,encoding="utf-8"):
            line=line.strip()
            if "=" in line and not line.startswith("#"):
                a,b=line.split("=",1); pairs.append((a.strip(),b.strip()))
    return pairs

def _qwen3(wav, key):
    import dashscope
    dashscope.base_http_api_url='https://dashscope.aliyuncs.com/api/v1'
    resp=dashscope.MultiModalConversation.call(api_key=key, model="qwen3-asr-flash",
        messages=[{"role":"user","content":[{"audio":wav}]}],
        asr_options={"enable_itn":True,"language":"zh"})
    return resp["output"]["choices"][0]["message"]["content"][0]["text"]

def transcribe_clip(path):
    """返回 [{start,end,text}]。优先阿里云百炼 Qwen3-ASR(更准)，无key回退本地 FunASR。
    口播段短，Qwen3 返回整段文本→作为一句(start=0,end=clip时长)，由渲染端切单行铺时间。"""
    ck=f"{path}:{os.path.getmtime(path)}"
    if ck in _CACHE: return _CACHE[ck]
    work=tempfile.mkdtemp(); wav=os.path.join(work,"a.wav")
    subprocess.run(["ffmpeg","-y","-loglevel","error","-i",path,"-ac","1","-ar","16000",wav],check=True)
    segs=[]
    dkey=_dashscope_key()
    if dkey:
        try:
            text=_qwen3(wav,dkey)
            if text.strip(): segs=[{"start":0.0,"end":_ffdur(path),"text":text.strip()}]
        except Exception as e:
            print("  Qwen3-ASR失败,回退本地FunASR:",e)
    if not segs:
        try:
            res=_model().generate(input=wav,batch_size_s=300,sentence_timestamp=True)
            for s in res[0].get("sentence_info",[]):
                segs.append({"start":s["start"]/1000.0,"end":s["end"]/1000.0,"text":s["text"].strip()})
        except Exception:
            segs=[]
    hw=_hotwords()  # 热词纠错(两条路都用)
    for s in segs:
        for a,b in hw: s["text"]=s["text"].replace(a,b)
    _CACHE[ck]=segs; return segs

def _spans(text):
    mark=[False]*len(text)
    for pat in KW:
        for m in re.finditer(pat,text):
            for i in range(m.start(),m.end()): mark[i]=True
    out=[];cur="";flag=None
    for i,ch in enumerate(text):
        if mark[i]!=flag and cur: out.append((cur,flag));cur=""
        cur+=ch;flag=mark[i]
    if cur:out.append((cur,flag))
    return out

def _split(draw,text,font,maxw):
    ch=[];cur=""
    for c in text:
        if draw.textlength(cur+c,font=font)>maxw and cur: ch.append(cur);cur=c
        else: cur+=c
    if cur:ch.append(cur)
    return ch

def render_caption_pngs(items, outdir, W, H):
    """items=[{text,start,end}] -> 透明PNG序列 + [{png,start,end}] (单行,关键词标黄)"""
    os.makedirs(outdir,exist_ok=True)
    fs=int(H*0.034); stroke=max(3,int(H*0.004)); maxw=int(W*0.9); mb=int(H*0.16)
    font=ImageFont.truetype(FONT,fs,index=FIDX); y=H-mb-fs
    probe=ImageDraw.Draw(Image.new("RGBA",(8,8))); table=[];n=0
    for it in items:
        txt=it["text"].strip().rstrip("，,。.")
        if not txt: continue
        chunks=_split(probe,txt,font,maxw)
        total=sum(len(c) for c in chunks) or 1; t=it["start"]
        for c in chunks:
            d=(it["end"]-it["start"])*(len(c)/total); cs,ce=t,t+d; t=ce
            img=Image.new("RGBA",(W,H),(0,0,0,0)); dr=ImageDraw.Draw(img)
            sp=_spans(c); tw=sum(dr.textlength(s,font=font) for s,_ in sp); x=(W-tw)/2
            for s,hi in sp:
                dr.text((x,y),s,font=font,fill=YELLOW if hi else WHITE,stroke_width=stroke,stroke_fill=OUT)
                x+=dr.textlength(s,font=font)
            png=os.path.join(outdir,f"cap_{n:03d}.png"); img.save(png)
            table.append({"png":png,"start":round(cs,3),"end":round(ce,3)}); n+=1
    return table

def burn(video, caps, out):
    """把字幕PNG按时间overlay烧到video上"""
    if not caps:
        subprocess.run(["ffmpeg","-y","-loglevel","error","-i",video,"-c","copy",out],check=True); return out
    cmd=["ffmpeg","-y","-loglevel","error","-i",video]
    for c in caps: cmd+=["-i",c["png"]]
    parts=[];prev="[0:v]"
    for i,c in enumerate(caps,1):
        tag=f"[t{i}]"; parts.append(f"{prev}[{i}:v]overlay=0:0:enable='between(t,{c['start']:.3f},{c['end']:.3f})'{tag}");prev=tag
    cmd+=["-filter_complex",";".join(parts),"-map",prev,"-map","0:a?","-c:a","copy",
          "-c:v","libx264","-pix_fmt","yuv420p","-crf","20","-preset","veryfast",out]
    subprocess.run(cmd,check=True); return out
