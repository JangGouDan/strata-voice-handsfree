@echo off
cd /d "%~dp0"
where py >nul 2>nul && (set PYCMD=py) || (set PYCMD=python)
rem 耳朵：单独窗口运行（关掉该窗口=关掉耳朵）
start "strata-voice-ear" %PYCMD% voice_handsfree.py
rem 嘴巴：在当前窗口运行（可选组件，缺依赖会提示安装命令）
%PYCMD% voice_mouth.py