# -*- coding: utf-8 -*-
"""strata-voice-handsfree · 嘴巴（TTS 扬声器播放，可选组件）

架构：
  监听 Strata 落盘的对话记录（%USERPROFILE%\\.strata\\data\\chats\\*.json）
    → 发现新的 assistant 完整回复（streaming=false）
    → 调 Strata 模型端点把回复总结成一至两句口语（端点不可用时兜底念开头+结尾）
    → 清洗 → edge-tts 合成（微软免费神经语音，在线）
    → 解码 → 扬声器播放（排队逐条播）

依赖（仅嘴巴需要，耳朵不需要）：
  pip install edge-tts pydub sounddevice numpy
  另需 ffmpeg 在 PATH 上（解码 mp3 用）

启动：python voice_mouth.py          （常驻后台）
试音：python voice_mouth.py test     （只合成播放一句测试语音，不监听）
"""
import asyncio
import json
import os
import re
import shutil
import sys
import time
import queue
import threading
import tempfile
import urllib.request
from pathlib import Path

# ---------------- 用户可配置 ----------------
CHAT_DIR = Path.home() / ".strata" / "data" / "chats"   # Strata 对话落盘目录
VOICE = "zh-CN-XiaoxiaoNeural"      # 微软神经女声；男声可换 zh-CN-YunxiNeural
MAX_CHARS = 1200                    # 单条回复最多朗读的字符数（超长截断）
POLL = 1.0                          # 扫描间隔（秒）

# 总结用 LLM：Strata 内置的 OpenAI 兼容端点。重启 Strata 后端口会变，
# 可用环境变量覆盖：STRATA_SUMMARY_URL / STRATA_SUMMARY_MODEL
SUMMARY_URL = os.environ.get("STRATA_SUMMARY_URL", "http://127.0.0.1:47831/v1/chat/completions")
SUMMARY_MODEL = os.environ.get("STRATA_SUMMARY_MODEL", "qwen4-35b-a3b-compact")
SUMMARY_TIMEOUT = 20                # 秒
SUMMARY_SYSTEM = ("你是语音播报的摘要器。把用户给的 Strata 回复压缩成一至两句口语中文，"
                  "供扬声器朗读：只保留结论、结果和需要用户回答的问题；去掉过程叙述、"
                  "列表细节、代码和格式符号；只输出摘要文字本身，不要引号、不要列表。")

LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "voice_mouth.log")
def log(msg):
    with open(LOG, "a", encoding="utf-8") as f:
        f.write("%s.%03d %s\n" % (time.strftime("%H:%M:%S"), int(time.time() * 1000) % 1000, msg))

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

try:
    import edge_tts
    import numpy as np
    from pydub import AudioSegment
    import sounddevice as sd
except ImportError:
    print("缺少依赖，请先运行：pip install edge-tts pydub sounddevice numpy")
    print("另外需要 ffmpeg 在 PATH 上（解码 mp3）：https://ffmpeg.org/download.html")
    sys.exit(1)

# ffmpeg：优先用 PATH 上的，找不到则按常见安装位置找，都找不到就留给 pydub 默认行为
_ffmpeg = shutil.which("ffmpeg")
if _ffmpeg:
    AudioSegment.converter = _ffmpeg
    AudioSegment.ffmpeg = _ffmpeg

# ---------------- 文本清洗 ----------------
def clean_text(t: str) -> str:
    t = re.sub(r"```.*?```", "（此处有一段代码，不朗读。）", t, flags=re.S)
    t = re.sub(r"`([^`]*)`", r"\1", t)
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)          # 链接只读文字
    t = re.sub(r"^#{1,6}\s*", "", t, flags=re.M)             # 标题符号
    t = re.sub(r"(\*\*|__|\*|_)(?=\s|$)", "", t)             # 加粗/斜体符号
    t = re.sub(r"\*\*([^*]+)\*\*", r"\1", t)
    t = re.sub(r"^\s*[-*]\s+", "", t, flags=re.M)            # 列表符号
    t = re.sub(r"^\s*>\s?", "", t, flags=re.M)               # 引用符号
    t = re.sub(r"\n{2,}", "。", t)
    t = re.sub(r"\s*\n\s*", "，", t)
    t = re.sub(r"[，。]{2,}", "。", t)
    return t.strip()

# ---------------- 合成 + 播放 ----------------
def synthesize_and_play(text: str):
    tmpdir = tempfile.mkdtemp(prefix="voicemouth_")
    mp3 = os.path.join(tmpdir, "tts.mp3")
    try:
        asyncio.run(edge_tts.Communicate(text, VOICE).save(mp3))
        seg = AudioSegment.from_mp3(mp3)
        seg = seg.set_channels(1).set_frame_rate(24000)
        frames = np.array(seg.get_array_of_samples(), dtype=np.int16)
        sd.play(frames, samplerate=24000)
        sd.wait()
        log("played %d chars, %.1fs audio" % (len(text), len(seg) / 1000.0))
    except Exception as e:
        log("TTS FAIL: %r" % e)
    finally:
        try: os.remove(mp3)
        except OSError: pass
        try: os.rmdir(tmpdir)
        except OSError: pass

# ---------------- 播放队列（单线程，逐条播） ----------------
q = queue.Queue()
def player_loop():
    while True:
        item = q.get()
        if item is None:
            break
        mid, kind, raw = item
        if kind == "ask":
            text = clean_text(raw)[:MAX_CHARS]          # 提问原样念，不总结
        else:
            try:
                text = summarize(raw)                  # 模型总结成一句再念
            except Exception as e:
                log("summary FAIL (%r), 兜底念开头+结尾" % e)
                text = head_tail(raw)
            if not text:
                text = head_tail(raw)
            text = clean_text(text)[:MAX_CHARS]
        if not text:
            continue
        log("speak %s [%s]: %s" % (mid, kind, text[:40]))
        synthesize_and_play(text)

# ---------------- 总结（LLM）与兜底选段 ----------------
def head_tail(text: str) -> str:
    """总结失败时的兜底：只念开头段+结尾段，中间明细不念。"""
    segs = [p.strip() for p in re.split(r"\n\s*\n", text or "") if p.strip()]
    if len(segs) >= 3:
        joiner = "" if segs[0][-1] in "。：，！？" else "。"
        return segs[0] + joiner + segs[-1]
    return "。".join(segs)

def summarize(text: str) -> str:
    """调 Strata 模型端点把回复压缩成一至两句口语，供朗读。失败抛异常由调用方兜底。"""
    payload = json.dumps({
        "model": SUMMARY_MODEL,
        "messages": [
            {"role": "system", "content": SUMMARY_SYSTEM},
            {"role": "user", "content": text[:3000]},
        ],
        "temperature": 0.3,
        "chat_template_kwargs": {"enable_thinking": False},
    }).encode("utf-8")
    req = urllib.request.Request(SUMMARY_URL, data=payload,
                                 headers={"Content-Type": "application/json",
                                          "Authorization": "Bearer strata"})
    with urllib.request.urlopen(req, timeout=SUMMARY_TIMEOUT) as r:
        out = json.loads(r.read().decode("utf-8"))
    return (out.get("choices") or [{}])[0].get("message", {}).get("content", "").strip()

def ask_question(m):
    """消息里若有 ask_user_question 工具调用，返回问题原文（直接念，不总结）。"""
    for t in reversed(m.get("tools") or []):
        if t.get("name") == "ask_user_question":
            parts = []
            for q in (t.get("args") or {}).get("questions") or []:
                qt = (q.get("question") or "").strip()
                if qt:
                    parts.append(qt)
            if parts:
                return "。".join(parts)
    return None

# ---------------- 聊天文件监听 ----------------
def scan_once(seen):
    """扫一遍所有聊天文件，返回 (新消息id, 清洗后文本) 列表。"""
    found = []
    for p in sorted(CHAT_DIR.glob("*.json")):
        if p.name == "index.json":
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue                                # 正在写入的半截文件，下一轮再读
        for m in data.get("session", {}).get("messages", []):
            if m.get("role") != "assistant":
                continue
            mid = m.get("id")
            if not mid or mid in seen or m.get("streaming"):
                continue
            kind = "ask" if ask_question(m) else "reply"
            raw = (ask_question(m) or m.get("content") or "").strip()
            if not raw:
                continue
            seen.add(mid)
            found.append((mid, kind, raw))
    return found

def baseline_seen():
    """启动时把已**完成**的 assistant 消息记为'已说过'，避免重启后重播旧消息。
    注意：正在流式写入的消息不能记——否则它完成时会被当作旧消息跳过，不播报。"""
    seen = set()
    for p in CHAT_DIR.glob("*.json"):
        if p.name == "index.json":
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        for m in data.get("session", {}).get("messages", []):
            if m.get("id") and not m.get("streaming"):
                seen.add(m["id"])
    return seen

def main_watch():
    if not CHAT_DIR.exists():
        print("找不到 Strata 对话目录：%s" % CHAT_DIR)
        print("请确认 Strata 已运行过，或在脚本顶部改 CHAT_DIR。")
        sys.exit(1)
    seen = baseline_seen()
    t = threading.Thread(target=player_loop, daemon=True)
    t.start()
    log("mouth started, baseline %d messages, voice=%s" % (len(seen), VOICE))
    while True:
        time.sleep(POLL)
        try:
            for mid, kind, raw in scan_once(seen):
                log("new reply %s [%s]: %s" % (mid, kind, raw[:40]))
                q.put((mid, kind, raw))
        except Exception as e:
            log("scan FAIL: %r" % e)

def main_test():
    print("试音中……")
    synthesize_and_play("嘴巴装好了，从现在开始，我的回复会用语音读给你听。")
    print("试音结束。")

if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "test":
        main_test()
    else:
        main_watch()
