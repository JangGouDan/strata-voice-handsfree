# -*- coding: utf-8 -*-
"""全免手语音对话实验版（2026-12-22）

架构：
  隐藏/最小化的 Edge 耳朵页（本服务 GET / 提供）
    → Web Speech API 连续聆听（zh-CN，与 Strata 输入框同款引擎）
    → 每句说完 POST /utterance 到本服务
    → 本服务：剪贴板写入转录 → 前台 Strata 窗口 → 模拟 Ctrl+V + Enter
    → 消息进入 Strata 完整 agent 管线（带联网搜索），回复直接出现在 Strata 里

启动：py voice_handsfree.py   （端口 8767）
"""
import ctypes
import json
import os
import re
import sys
import time
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "voice_handsfree.log")
def log(msg):
    with open(LOG, "a", encoding="utf-8") as f:
        f.write("%s.%03d %s\n" % (time.strftime("%H:%M:%S"), int(time.time() * 1000) % 1000, msg))

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

# ---------------- 用户可配置 ----------------
PORT = 8767          # 本地服务端口
TITLE_PREFIX = "Strata"   # 目标窗口标题前缀（Strata，或改成别的带输入框的应用）
WAKES = ["贾维斯", "jarvis"]  # 唤醒词：句子里含它们才发送

# ---------------- Win32 注入 ----------------
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002
VK_CONTROL, VK_V, VK_RETURN, VK_MENU = 0x11, 0x56, 0x0D, 0x12
KEYEVENTF_KEYUP = 0x0002
SW_RESTORE = 9

user32.GetWindowTextW.restype = ctypes.c_int
user32.GetWindowLongW.restype = ctypes.c_long
user32.FindWindowW.restype = ctypes.c_void_p
kernel32.GlobalAlloc.restype = ctypes.c_void_p
kernel32.GlobalLock.restype = ctypes.c_void_p
user32.GetForegroundWindow.restype = ctypes.c_void_p
user32.IsWindowVisible.restype = ctypes.c_bool
user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
user32.IsIconic.restype = ctypes.c_bool
kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]

EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)


def find_strata_window():
    """按标题前缀 'Strata' 找主窗口（标题含版本号，不能精确匹配）。"""
    found = []

    def cb(hwnd, lparam):
        n = user32.GetWindowTextLengthW(hwnd)
        if n > 0:
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            if buf.value.startswith(TITLE_PREFIX) and user32.IsWindowVisible(hwnd):
                found.append(hwnd)
        return True

    user32.EnumWindows(EnumWindowsProc(cb), None)
    return found[0] if found else None


def set_clipboard(text):
    if not user32.OpenClipboard(None):
        return False
    try:
        user32.EmptyClipboard()
        data = text.encode("utf-16-le") + b"\x00\x00"
        h = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not h:
            return False
        p = kernel32.GlobalLock(h)
        ctypes.memmove(p, data, len(data))
        kernel32.GlobalUnlock(h)
        user32.SetClipboardData(CF_UNICODETEXT, h)
        return True
    finally:
        user32.CloseClipboard()


def foreground(hwnd):
    """把 Strata 窗口置为前台。

    实测（2026-12-22 诊断）：AttachThreadInput+SetForegroundWindow 无效；
    先按一个无害的 Alt 键释放系统"前台锁"，再 SetForegroundWindow 才成功。
    """
    for _ in range(3):
        if user32.GetForegroundWindow() == hwnd:
            return True
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
        # 无害 Alt 按压：释放前台锁（后台进程直接 SetForegroundWindow 会被拦）
        user32.keybd_event(VK_MENU, 0x38, 0, 0)
        user32.keybd_event(VK_MENU, 0x38, KEYEVENTF_KEYUP, 0)
        time.sleep(0.04)
        user32.SetForegroundWindow(hwnd)
        time.sleep(0.06)
    return user32.GetForegroundWindow() == hwnd


def paste_and_enter():
    time.sleep(0.15)  # 等焦点切换稳定
    user32.keybd_event(VK_CONTROL, 0x1D, 0, 0)
    user32.keybd_event(VK_V, 0x44, 0, 0)
    user32.keybd_event(VK_V, 0x44, KEYEVENTF_KEYUP, 0)
    user32.keybd_event(VK_CONTROL, 0x1D, KEYEVENTF_KEYUP, 0)
    time.sleep(0.15)  # 等粘贴落地
    user32.keybd_event(VK_RETURN, 0x28, 0, 0)
    user32.keybd_event(VK_RETURN, 0x28, KEYEVENTF_KEYUP, 0)


def inject(text):
    hwnd = find_strata_window()
    if not hwnd:
        return "Strata 窗口未找到（确认 Strata 在运行）"
    if not set_clipboard(text):
        return "剪贴板写入失败"
    focused = foreground(hwnd)
    paste_and_enter()
    return "ok" + ("" if focused else "（警告：未能把 Strata 置为前台，粘贴可能落空）")


# ---------------- 耳朵页 ----------------
EAR_HTML = r"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>耳朵（全免手语音）</title>
<style>
 body{background:#0d1117;color:#e6edf3;font-family:"Microsoft YaHei",sans-serif;margin:0}
 .wrap{max-width:700px;margin:0 auto;padding:20px}
 h1{font-size:16px} .sub{color:#8b949e;font-size:12px}
 .panel{background:#161b22;border:1px solid #30363d;border-radius:10px;padding:12px 16px;margin-top:10px}
 .dot{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:6px}
 .live{background:#3fb950}.err{background:#f85149}.idle{background:#8b949e}
 #interim{color:#8b949e;font-size:15px;min-height:22px}
 #sent{font-size:13px;color:#8b949e}
</style></head><body><div class="wrap">
<h1>耳朵 · 全免手语音 → Strata</h1>
<div class="sub">唤醒词"__WAKES_TXT__"：句子里含它才自动发送进目标窗口并回车；其余一律忽略。可最小化本窗口。</div>
<div class="panel"><span id="st"><span class="dot idle"></span>启动中…</span></div>
<div class="panel"><div id="interim"></div><div id="sent"></div></div>
<script>
"use strict";
const st=document.getElementById('st'),interim=document.getElementById('interim'),sent=document.getElementById('sent');
const SR=window.SpeechRecognition||window.webkitSpeechRecognition;
let finals=[],pending='',rec=null,started=false;
let lastAt=0,wd=null,ignoreUntil=0;
const WD_MS=3000;
function setStatus(cls,txt){st.innerHTML='<span class="dot '+cls+'"></span>'+txt;}
function post(text){
  ignoreUntil=Date.now()+1500;
  fetch('/utterance',{method:'POST',headers:{'Content-Type':'text/plain;charset=utf-8'},body:text})
    .then(r=>r.json()).then(j=>{sent.textContent='已发送（静默'+((Date.now()-lastAt)/1000).toFixed(1)+'s后发出）：'+text+' → '+j.result;finals=[];pending='';interim.textContent='';})
    .catch(e=>{sent.textContent='发送失败：'+e.message;});
}
const WAKES=__WAKES__;
function flush(fromWatch){
  const raw=(finals.join('')+pending).trim();
  finals=[];pending='';interim.textContent='';
  if(!raw)return;
  const low=raw.toLowerCase();
  const hit=WAKES.some(w=>low.includes(w));
  if(!hit){if(!fromWatch)sent.textContent='未唤醒（需说「'+WAKES[0]+'」）：'+raw;return;}
  const content=raw.replace(/[\s。，、！？.,!?…~]/g,'').replace(new RegExp(__STRIP_RE__,'gi'),'');
  post(content||raw);  // 只说了唤醒词时原样发送，让我应答"在"
}
function armWD(){clearTimeout(wd);wd=setTimeout(()=>flush(true),WD_MS);}
function makeRec(){
  const r=new SR();r.lang='zh-CN';r.continuous=true;r.interimResults=true;
  r.onresult=ev=>{if(Date.now()<ignoreUntil)return;lastAt=Date.now();let ip='';
    for(let i=ev.resultIndex;i<ev.results.length;i++){const t=ev.results[i][0].transcript.trim();
      if(ev.results[i].isFinal){if(t){finals.push(t);pending='';}}else{ip+=t;pending=t;}}
    interim.textContent=finals.join('')+(ip?' 〔'+ip+'〕':'');armWD();};
  r.onspeechend=()=>{lastAt=Date.now();flush(false);};
  r.onerror=ev=>{if(ev.error==='no-speech'||ev.error==='aborted')return;
    setStatus('err','识别错误：'+ev.error);};
  r.onend=()=>{flush();if(started){setTimeout(()=>{try{r.start();}catch(e){}},800);}};
  return r;
}
function start(){
  if(!SR){setStatus('err','此浏览器不支持 Web Speech，请用 Edge 打开');return;}
  started=true;rec=rec||makeRec();
  const tryStart=()=>{try{rec.start();setStatus('live','正在聆听…请说话');}catch(e){setTimeout(tryStart,1500);}};
  tryStart();
}
window.addEventListener('load',()=>setTimeout(start,500));
</script></div></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path in ("/", "/index.html"):
            body = (EAR_HTML
                    .replace("__WAKES__", json.dumps(WAKES, ensure_ascii=False))
                    .replace("__STRIP_RE__", json.dumps("|".join(re.escape(w) for w in WAKES)))
                    .replace("__WAKES_TXT__", "/".join(WAKES))
                    .encode("utf-8"))
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        if self.path != "/utterance":
            self.send_response(404)
            self.end_headers()
            return
        n = int(self.headers.get("Content-Length", 0))
        text = self.rfile.read(n).decode("utf-8").strip()
        if not text:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"result":"empty"}')
            return
        t0 = time.time()
        log("recv: " + text)
        result = inject(text)
        log("done: %s in %.2fs" % (result, time.time() - t0))
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps({"result": result}).encode("utf-8"))

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"voice_handsfree 服务已启动：http://127.0.0.1:{PORT}/", flush=True)
    srv.serve_forever()