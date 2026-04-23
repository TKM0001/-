@echo off
chcp 65001 >nul
title 经营决策智脑 - 一键启动

echo  ╔══════════════════════════════════════════════════╗
echo  ║       经营决策智脑 — 前端 + 后端 + FastAPI        ║
echo  ╚══════════════════════════════════════════════════╝
echo.

REM ──── 0. 环境检测 ────
python --version >nul 2>&1
if errorlevel 1 (
    echo   [X] 未检测到 Python，请先安装 Python 3.10+
    echo       下载地址: https://www.python.org/downloads/
    pause & exit /b 1
)
for /f "tokens=2 delims= " %%v in ('python --version 2^>^&1') do echo   [*] Python %%v

REM ──── 1. 安装依赖（增量） ────
echo.
echo  ── [1/3] 检查并安装依赖 ───────────────────────────
if exist "requirements.txt" (
    pip install -q -r requirements.txt
    echo   [*] 依赖已就绪
) else (
    echo   [!] 未找到 requirements.txt，跳过依赖安装
)

REM ──── 2. 启动 FastAPI 后端 ────
echo.
echo  ── [2/3] 启动 FastAPI 后端 ────────────────────────
start "FastAPI 后端" cmd /k "chcp 65001 >nul & title FastAPI 后端 & cd /d %~dp0 && python -m uvicorn main:app --host 0.0.0.0 --port 8000"
timeout /t 4 /nobreak >nul
echo   [*] 后端地址 : http://localhost:8000
echo   [*] API 文档 : http://localhost:8000/docs

REM ──── 3. 启动 Streamlit 前端 ────
echo.
echo  ── [3/3] 启动 Streamlit 前端 ──────────────────────
start "Streamlit 前端" cmd /k "chcp 65001 >nul & title Streamlit 前端 & cd /d %~dp0 && streamlit run app_streamlit.py"
echo   [*] 前端地址 : http://localhost:8501

REM ──── 完成 ────
echo.
echo  ╔══════════════════════════════════════════════════╗
echo  ║                   启动完成                        ║
echo  ╠──────────────────────────────────────────────────╣
echo  ║  FastAPI 后端  http://localhost:8000             ║
echo  ║  Streamlit前端  http://localhost:8501            ║
echo  ║  API Swagger   http://localhost:8000/docs         ║
echo  ╚══════════════════════════════════════════════════╝
echo.
echo   关闭服务 = 关闭对应窗口即可
echo.
pause
