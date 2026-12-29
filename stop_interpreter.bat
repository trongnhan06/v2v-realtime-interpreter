@echo off
setlocal
chcp 65001 >nul
title Phien Dich Realtime - Stop
set "EXIT_CODE=0"
set "SILENT="
if /I "%~1"=="-Silent" set "SILENT=1"
echo.
echo ==============================================================
echo   PHIEN DICH TAI NGHE REALTIME - v1.7-turbo-diarization-world (1-Click Stop)
echo   Tat sach Sidecar + Web Cockpit + llama-server thuoc D:\BTL
echo ==============================================================
echo.
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='SilentlyContinue'; $repo='D:\BTL'; $isOwn={param([int]$targetId) $proc=Get-CimInstance Win32_Process -Filter ('ProcessId = ' + $targetId) -ErrorAction SilentlyContinue; if($null -eq $proc){ return $false }; $text=(([string]$proc.ExecutablePath)+' '+([string]$proc.CommandLine)).ToLowerInvariant(); return ($text.Contains($repo.ToLowerInvariant())) -or ($text.Contains('v2vinterpreter.web.dll')) -or ($text.Contains('app.main:app'))}; $client=New-Object System.Net.Http.HttpClient; $client.Timeout=[TimeSpan]::FromSeconds(2); try { $null=$client.PostAsync('http://127.0.0.1:8001/api/session/stop',(New-Object System.Net.Http.StringContent(''))).GetAwaiter().GetResult() } catch { }; $client.Dispose(); $ids=New-Object System.Collections.Generic.List[int]; foreach($port in @(8001,5000,8081)){ foreach($conn in @(Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue)){ $ownerId=[int]$conn.OwningProcess; if($ownerId -gt 0 -and -not $ids.Contains($ownerId) -and (& $isOwn $ownerId)){ $ids.Add($ownerId) } } }; foreach($proc in @(Get-Process -Name 'llama-server' -ErrorAction SilentlyContinue)){ if((& $isOwn ([int]$proc.Id)) -and -not $ids.Contains([int]$proc.Id)){ $ids.Add([int]$proc.Id) } }; foreach($ownerId in $ids){ & taskkill.exe /PID $ownerId /T /F 2>$null | Out-Null }; $left=-1; $deadline=(Get-Date).AddSeconds(5); while((Get-Date) -lt $deadline){ $left=0; foreach($port in @(8001,5000,8081)){ $left=$left+@(Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue).Count }; $left=$left+@(Get-Process -Name 'llama-server' -ErrorAction SilentlyContinue).Count; if($left -eq 0){ break }; Start-Sleep -Milliseconds 500 }; if($left -eq 0){ Write-Host '[OK] Da tat sach toan bo ung dung Phien Dich (0 tien trinh sot).' -ForegroundColor Green; exit 0 } else { Write-Host ('[!] Van con ' + $left + ' tien trinh/cong chua tat - hay chay lai hoac kiem tra Task Manager.') -ForegroundColor Yellow; exit 1 }"
set "EXIT_CODE=%ERRORLEVEL%"
if not "%EXIT_CODE%"=="0" (
    echo.
    echo [LOI] Tat ung dung chua sach [ma %EXIT_CODE%].
    if not defined SILENT pause
)
if not defined SILENT pause
exit /b %EXIT_CODE%
