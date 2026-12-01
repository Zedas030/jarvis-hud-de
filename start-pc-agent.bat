@echo off
rem The PC agent: tunnel to the Jarvis server, PC functions, GPU for voice and Whisper (agent\pc_agent.py).
rem Autostart without a window: scripts\install-pc-agent.ps1
title Jarvis PC-Agent
cd /d "%~dp0"
".venv\Scripts\python.exe" agent\pc_agent.py
pause
