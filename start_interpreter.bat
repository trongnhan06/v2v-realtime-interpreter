@echo off
setlocal
chcp 65001 >nul
title Phien Dich Realtime - Localhost Launcher
set "EXIT_CODE=0"
set "SMOKE_TEST="
if not "%~1"=="" for %%A in (%*) do (
    if /I "%%~A"=="-SmokeTest" set "SMOKE_TEST=1"
)
echo.
echo ==============================================================
echo   PHIEN DICH TAI NGHE REALTIME - v1.7-turbo-diarization-world (1-Click Launcher)
echo   Web Cockpit: http://localhost:5000   AI Engine: 127.0.0.1:8001
echo ==============================================================
echo.
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start_app.ps1" %*
set "EXIT_CODE=%ERRORLEVEL%"
if not "%EXIT_CODE%"=="0" (
    echo.
    echo [LOI] Khoi dong that bai [ma %EXIT_CODE%]. Xem chi tiet trong thu muc logs\.
    if not defined SMOKE_TEST pause
)
exit /b %EXIT_CODE%
