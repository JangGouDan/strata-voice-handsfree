# strata-voice-handsfree · Strata 全免手语音对话

戴着耳机说话，不打字、不点按钮：句子含唤醒词时，自动送进 Strata 输入框并回车提交，
回复由 Strata 的完整 agent 管线（带联网搜索等工具）产生。
可选的"嘴巴"组件用微软免费神经语音把回复读出来（扬声器播放）。

## 它不是什么 / 它是什么

- **不是 Strata 插件**：不进 Strata 目录、不修改 Strata 源码，是一个独立的轻量伴随程序。
  别人下载后放在任意文件夹、运行即可，不需要 Strata 的插件机制。
- **耳朵轻量化**：只用 Python 标准库，**零第三方依赖、不部署任何额外模型**；
  语音识别用浏览器内置 Web Speech（Edge/Chrome 自带，零额外开销）；
  服务空闲时几乎不占 CPU/内存。
- **嘴巴（可选）**：TTS 扬声器播放，需要 `pip install edge-tts pydub sounddevice numpy`
  和 ffmpeg（合成走微软免费神经语音服务，在线）。朗读内容先经 Strata 模型端点
  总结成一句（端点不可用时自动兜底念开头+结尾）。
- **仅 Windows**：剪贴板 / 前台窗口 / 键盘模拟走 Win32 API。

## 原理（链路很短）

```
麦克风说话
   ↓  浏览器内置 Web Speech 连续识别
耳朵页（Edge/Chrome 的一个隐藏/最小化窗口，由本服务提供）
   ↓  句子含唤醒词 → POST 到本地服务（127.0.0.1，不出机器）
伴随服务（Python 标准库，约 300 行）
   ↓  写剪贴板 → 置前台目标窗口 → 模拟 Ctrl+V + Enter
目标应用输入框（默认 Strata）→ 完整 agent 管线
```

## 要求

- Windows 10 / 11
- Python 3.8+（实测 3.12）
- Edge 或 Chrome（Web Speech API）
- Strata 在运行（或在配置里把 `TITLE_PREFIX` 改成别的带输入框的应用）

## 安装使用（3 步）

1. 下载/clone 本仓库到任意目录；
2. 双击 `start.bat`（耳朵单独窗口 + 嘴巴当前窗口一起启动；
   只要耳朵的话命令行 `python voice_handsfree.py`）；
3. 用 **Edge** 打开 http://127.0.0.1:8767 ，允许麦克风，然后最小化该窗口。

之后直接说话即可。页面会实时显示识别中间结果，发送后显示
"已发送（静默 X.Xs 后发出）：… → ok"，方便读延迟。

## 嘴巴（TTS 播放，可选）

`voice_mouth.py` 监听 Strata 落盘的对话记录（`~/.strata/data/chats/`），
发现新的完整回复后，**调 Strata 模型端点把回复总结成一至两句口语**再合成播放，
多条排队逐条播——你听到的是摘要，不是全文。向你提出的问题（ask_user_question）
原样朗读、不总结。若模型端点连不上（比如 Strata 重启后端口变了），自动兜底
只念回复的开头一句 + 结尾总结。打字得到的回复也会被朗读。启动时把已有消息
记为"已说过"，重启不重播旧消息。

```
pip install edge-tts pydub sounddevice numpy   # 依赖（耳朵不需要）
# 另需 ffmpeg 在 PATH 上（解码 mp3）
python voice_mouth.py test    # 试音一句，确认音色/音量
python voice_mouth.py         # 常驻监听
```

| 配置项（脚本顶部） | 默认值 | 说明 |
|---|---|---|
| `VOICE` | `zh-CN-XiaoxiaoNeural` | 音色；男声 `zh-CN-YunxiNeural` |
| `MAX_CHARS` | 1200 | 单条回复最多朗读字符数 |
| `POLL` | 1.0 | 扫描间隔（秒） |
| `CHAT_DIR` | `~/.strata/data/chats` | 对话记录目录 |
| `SUMMARY_URL` | Strata 模型端点 | 总结用 LLM；环境变量 `STRATA_SUMMARY_URL` 可覆盖 |
| `SUMMARY_MODEL` | `qwen4-35b-a3b-compact` | 总结模型；环境变量 `STRATA_SUMMARY_MODEL` 可覆盖 |

## 配置（都在 voice_handsfree.py 顶部）

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `PORT` | 8767 | 本地服务端口 |
| `TITLE_PREFIX` | `"Strata"` | 目标窗口标题前缀 |
| `WAKES` | `["贾维斯", "jarvis"]` | 唤醒词；含它们的句子才发送 |

页面脚本里的 `WD_MS`（默认 3000）是看门狗静默阈值，改小可降延迟、改大可防误发。

## 常见问题

- **说完到发送约 3 秒，能更快吗？** 浏览器连续识别的端点检测慢，本项目用看门狗
  （识别结果 3 秒无变化即发）绕开它；注入本身约 0.4 秒。改 `WD_MS` 可调。
- **环境噪声会不会误发？** 不会：句子里不含唤醒词一律忽略（页面显示"未唤醒"）。
- **麦克风数据上传吗？** 识别由浏览器自带引擎完成（是否走云由浏览器实现决定）；
  本服务只接收最终文本并在本机注入，不向任何外部地址上传。
- **只说唤醒词会怎样？** 原样发送，agent 会应答（如"在，请讲"）。

## 许可证

MIT，见 [LICENSE](LICENSE)。
