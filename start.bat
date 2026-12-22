@echo off
cd /d "%~dp0"
where py >nul 2>nul && (py voice_handsfree.py) || (python voice_handsfree.py)