<#
.SYNOPSIS
    1-Click launcher cho "Phien Dich Tai Nghe Realtime" v1.7-turbo-diarization-world (localhost).

.DESCRIPTION
    Khoi dong day du he thong 2 tang tren 1 may Windows 11:

      1. Python AI Engine Sidecar  -> http://127.0.0.1:8001  (FastAPI + 4 engine)
         VAD (CPU) + ASR (GPU) + llama-server MT (127.0.0.1:8081) + TTS (CPU)
      2. C# .NET 8.0 Blazor Cockpit -> http://localhost:5000  (Blazor Interactive Server)

    Script kiem tra moi truong, build Release khi can, cho ca 4 engine san sang,
    mo trinh duyet, va LUON don sach trong khoi `finally`:
    dung phien (khoi phuc am luong pycaw) -> tat cay tien trinh Web + Sidecar ->
    0 tien trinh `llama-server.exe` / `dotnet` sot lai, giai phong ca 2 cong.

.PARAMETER SidecarPort
    Cong cua Python AI Engine Sidecar (mac dinh 8001).

.PARAMETER WebPort
    Cong cua C# Blazor Cockpit (mac dinh 5000).

.PARAMETER NoBrowser
    Khong tu mo trinh duyet (che do thuong).

.PARAMETER SkipBuild
    Bo qua buoc `dotnet build` khi DLL Release da ton tai.

.PARAMETER SmokeTest
    Bat that ca he thong, kiem tra /api/health + / + /downloads/transcript,
    in `LAUNCHER_SMOKE_PASS ...`, roi tat sach va thoat ma 0.

.PARAMETER StartupTimeoutSeconds
    Thoi gian cho toi da (giay) cho Sidecar va Web san sang (mac dinh 90).

.EXAMPLE
    powershell -NoLogo -ExecutionPolicy Bypass -File D:\BTL\scripts\start_app.ps1 -SmokeTest

.EXAMPLE
    powershell -NoLogo -ExecutionPolicy Bypass -File D:\BTL\scripts\start_app.ps1 -NoBrowser
#>
[CmdletBinding()]
param(
    [int]$SidecarPort = 8001,
    [int]$WebPort = 5000,
    [switch]$NoBrowser,
    [switch]$SkipBuild,
    [switch]$SmokeTest,
    [int]$StartupTimeoutSeconds = 90
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# --------------------------------------------------------------------------------------
# Paths & constants
# --------------------------------------------------------------------------------------
$RepoRoot = Split-Path -Parent $PSScriptRoot
$LogDir = Join-Path $RepoRoot 'logs'
$VenvPython = Join-Path $RepoRoot '.venv\Scripts\python.exe'
$SidecarDir = Join-Path $RepoRoot 'backend'
$WebRoot = Join-Path $RepoRoot 'web'
$WebProjectDir = Join-Path $WebRoot 'V2VInterpreter.Web'
$SolutionPath = Join-Path $WebRoot 'V2VInterpreter.sln'
$WebDll = Join-Path $WebProjectDir 'bin\Release\net8.0\V2VInterpreter.Web.dll'
$AsrModelDir = Join-Path $RepoRoot 'models\asr\faster-whisper-large-v3-turbo'
$MtModelFile = Join-Path $RepoRoot 'models\mt\HY-MT1.5-1.8B-Q4_K_M.gguf'
$TtsModelDir = Join-Path $RepoRoot 'models\tts'
$LlamaExe = Join-Path $RepoRoot 'models\llama-bin\llama-server.exe'
$LlamaPort = 8081

$SidecarOutLog = Join-Path $LogDir 'sidecar.out.log'
$SidecarErrLog = Join-Path $LogDir 'sidecar.err.log'
$WebOutLog = Join-Path $LogDir 'web.out.log'
$WebErrLog = Join-Path $LogDir 'web.err.log'
$BuildLog = Join-Path $LogDir 'build.log'

$HealthUrl = "http://127.0.0.1:$SidecarPort/api/health"
$SessionStopUrl = "http://127.0.0.1:$SidecarPort/api/session/stop"
$WebHomeUrl = "http://localhost:$WebPort/"
$WebExportUrl = "http://localhost:$WebPort/downloads/transcript?format=txt"

# --------------------------------------------------------------------------------------
# Console helpers
# --------------------------------------------------------------------------------------
function Write-Step {
    param([string]$Message)
    Write-Host "[*] $Message" -ForegroundColor Cyan
}

function Write-Ok {
    param([string]$Message)
    Write-Host "[OK] $Message" -ForegroundColor Green
}

function Write-Warn {
    param([string]$Message)
    Write-Host "[!] $Message" -ForegroundColor Yellow
}

function Write-Fail {
    param([string]$Message)
    Write-Host "[X] $Message" -ForegroundColor Red
}

function Get-LogTail {
    param([string]$Path, [int]$Lines = 20)
    if (-not (Test-Path -LiteralPath $Path)) {
        return "(khong co tep log: $Path)"
    }
    $tail = @(Get-Content -LiteralPath $Path -Encoding UTF8 -Tail $Lines -ErrorAction SilentlyContinue)
    if ($tail.Count -eq 0) {
        return "(tep log rong: $Path)"
    }
    return ($tail -join [Environment]::NewLine)
}

# --------------------------------------------------------------------------------------
# HTTP helpers (System.Net.Http, khong phu thuoc IE engine cua PowerShell 5.1)
# --------------------------------------------------------------------------------------
Add-Type -AssemblyName System.Net.Http
$script:HttpClient = New-Object System.Net.Http.HttpClient
$script:HttpClient.Timeout = [TimeSpan]::FromSeconds(4)

function Invoke-HttpGet {
    param([string]$Url)
    try {
        $response = $script:HttpClient.GetAsync($Url).GetAwaiter().GetResult()
        try {
            $body = $response.Content.ReadAsStringAsync().GetAwaiter().GetResult()
            $code = [int]$response.StatusCode
        }
        finally {
            $response.Dispose()
        }
        return [pscustomobject]@{ StatusCode = $code; Body = $body }
    }
    catch {
        return [pscustomobject]@{ StatusCode = 0; Body = $_.Exception.Message }
    }
}

function Invoke-HttpPost {
    param([string]$Url)
    try {
        $content = New-Object System.Net.Http.StringContent -ArgumentList '', ([System.Text.Encoding]::UTF8), 'application/json'
        try {
            $response = $script:HttpClient.PostAsync($Url, $content).GetAwaiter().GetResult()
            $response.Dispose()
        }
        finally {
            $content.Dispose()
        }
        return $true
    }
    catch {
        return $false
    }
}

# --------------------------------------------------------------------------------------
# Environment / readiness helpers
# --------------------------------------------------------------------------------------
function Test-PortFree {
    param([int]$Port)
    $listeners = [System.Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners()
    foreach ($listener in $listeners) {
        if ($listener.Port -eq $Port) {
            return $false
        }
    }
    return $true
}

function Wait-PortsFree {
    param([int[]]$Ports, [int]$TimeoutSeconds = 10)
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        $busy = @($Ports | Where-Object { -not (Test-PortFree -Port $_) })
        if ($busy.Count -eq 0) {
            return $true
        }
        Start-Sleep -Milliseconds 400
    }
    return $false
}

function Get-PortOwnerProcessIds {
    param([int]$Port)
    $ownerIds = New-Object System.Collections.Generic.List[int]
    $connections = @(Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue)
    foreach ($connection in $connections) {
        $owner = [int]$connection.OwningProcess
        if ($owner -gt 0 -and -not $ownerIds.Contains($owner)) {
            $ownerIds.Add($owner)
        }
    }
    return $ownerIds
}

function Test-IsOwnAppProcess {
    param([int]$ProcessId)
    $process = Get-CimInstance Win32_Process -Filter ("ProcessId = " + $ProcessId) -ErrorAction SilentlyContinue
    if ($null -eq $process) {
        return $false
    }

    $needles = @(
        $RepoRoot.ToLowerInvariant(),
        'app.main:app',
        'v2vinterpreter.web.dll',
        'models\llama-bin\llama-server.exe'
    )

    $candidates = New-Object System.Collections.Generic.List[string]
    if ($null -ne $process.ExecutablePath) {
        $candidates.Add(([string]$process.ExecutablePath).ToLowerInvariant())
    }
    if ($null -ne $process.CommandLine) {
        $candidates.Add(([string]$process.CommandLine).ToLowerInvariant())
    }

    foreach ($candidate in $candidates) {
        if ($candidate.Length -eq 0) {
            continue
        }
        foreach ($needle in $needles) {
            if ($candidate.Contains($needle)) {
                return $true
            }
        }
    }
    return $false
}

function Wait-SidecarReady {
    param([System.Diagnostics.Process]$Process, [int]$TimeoutSeconds)
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    $lastStatus = 'chua co phan hoi'
    while ((Get-Date) -lt $deadline) {
        if ($Process.HasExited) {
            throw ("Sidecar dung som (exit code " + $Process.ExitCode + "). 20 dong cuoi sidecar.err.log:" + [Environment]::NewLine + (Get-LogTail -Path $SidecarErrLog -Lines 20))
        }
        $result = Invoke-HttpGet -Url $HealthUrl
        if ($result.StatusCode -eq 200) {
            $health = $null
            try {
                $health = $result.Body | ConvertFrom-Json
            }
            catch {
                $health = $null
            }
            if ($null -ne $health) {
                $names = @($health.PSObject.Properties.Name)
                $status = ''
                $llamaReady = $false
                if ($names -contains 'status') { $status = [string]$health.status }
                if ($names -contains 'llamaServerReady') { $llamaReady = [bool]$health.llamaServerReady }
                $lastStatus = "status=$status llamaServerReady=$llamaReady"
                if ($status -eq 'ok' -and $llamaReady) {
                    return $health
                }
            }
        }
        Start-Sleep -Milliseconds 750
    }
    throw ("Het thoi gian cho Sidecar (" + $TimeoutSeconds + " s; trang thai cuoi: " + $lastStatus + "). 20 dong cuoi sidecar.err.log:" + [Environment]::NewLine + (Get-LogTail -Path $SidecarErrLog -Lines 20))
}

function Wait-HttpOk {
    param([string]$Url, [System.Diagnostics.Process]$Process, [int]$TimeoutSeconds, [string]$Label)
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    $lastCode = 0
    while ((Get-Date) -lt $deadline) {
        if ($Process.HasExited) {
            throw ($Label + " dung som (exit code " + $Process.ExitCode + "). 20 dong cuoi web.err.log:" + [Environment]::NewLine + (Get-LogTail -Path $WebErrLog -Lines 20))
        }
        $result = Invoke-HttpGet -Url $Url
        $lastCode = $result.StatusCode
        if ($lastCode -eq 200) {
            return $result
        }
        Start-Sleep -Milliseconds 500
    }
    throw ($Label + " khong tra HTTP 200 trong " + $TimeoutSeconds + " s (ma cuoi: " + $lastCode + "). 20 dong cuoi web.err.log:" + [Environment]::NewLine + (Get-LogTail -Path $WebErrLog -Lines 20))
}

function Stop-ProcessTree {
    param([System.Diagnostics.Process]$Process, [string]$Label)
    if ($null -eq $Process) {
        return
    }
    $processId = $Process.Id
    try {
        if (-not $Process.HasExited) {
            Stop-Process -Id $processId -ErrorAction SilentlyContinue
            $null = $Process.WaitForExit(5000)
        }
    }
    catch {
        Write-Warn ("Khong dung mem duoc " + $Label + " (PID " + $processId + "): " + $_.Exception.Message)
    }
    if ($null -ne (Get-Process -Id $processId -ErrorAction SilentlyContinue)) {
        try {
            & taskkill.exe /PID $processId /T /F 2>&1 | Out-Null
            Start-Sleep -Milliseconds 500
        }
        catch {
            Write-Warn ("taskkill that bai cho " + $Label + " (PID " + $processId + ")")
        }
    }
}

# --------------------------------------------------------------------------------------
# Step 1 - Pre-flight checks
# --------------------------------------------------------------------------------------
Write-Host ""
Write-Host "==============================================================" -ForegroundColor DarkCyan
Write-Host "  PHIEN DICH TAI NGHE REALTIME - v1.7-turbo-diarization-world (Localhost)" -ForegroundColor White
Write-Host "==============================================================" -ForegroundColor DarkCyan
Write-Step "Buoc 1/4: Kiem tra moi truong (Python 3.12, 4 engine, .NET 8.0)"

$problems = New-Object System.Collections.Generic.List[string]
if (-not (Test-Path -LiteralPath $VenvPython)) {
    $problems.Add("Thieu Python venv: $VenvPython")
}
if (-not (Test-Path -LiteralPath (Join-Path $AsrModelDir 'model.bin'))) {
    $problems.Add("Thieu mo hinh ASR: $AsrModelDir")
}
if (-not (Test-Path -LiteralPath $MtModelFile)) {
    $problems.Add("Thieu mo hinh MT: $MtModelFile")
}
if (-not (Test-Path -LiteralPath $TtsModelDir)) {
    $problems.Add("Thieu thu muc TTS: $TtsModelDir")
}
if (-not (Test-Path -LiteralPath $LlamaExe)) {
    $problems.Add("Thieu llama-server.exe: $LlamaExe")
}
$dotnetCommand = Get-Command dotnet -ErrorAction SilentlyContinue
if ($null -eq $dotnetCommand) {
    $problems.Add("Khong tim thay lenh 'dotnet' trong PATH (can .NET 8.0.428 SDK).")
}

if ($problems.Count -gt 0) {
    foreach ($problem in $problems) {
        Write-Fail $problem
    }
    Write-Fail "Moi truong chua san sang. Xem lai USER_GUIDE.md muc 'Xu ly su co'."
    exit 1
}

$busyPorts = New-Object System.Collections.Generic.List[int]
foreach ($portToCheck in @($SidecarPort, $WebPort, $LlamaPort)) {
    if (-not (Test-PortFree -Port $portToCheck)) {
        $busyPorts.Add($portToCheck)
    }
}
if ($busyPorts.Count -gt 0) {
    $ownProcessIds = New-Object System.Collections.Generic.List[int]
    $foreignOwners = New-Object System.Collections.Generic.List[string]
    $unattributedPorts = New-Object System.Collections.Generic.List[int]

    foreach ($busyPort in $busyPorts) {
        $ownerIds = @(Get-PortOwnerProcessIds -Port $busyPort)
        if ($ownerIds.Count -eq 0) {
            $unattributedPorts.Add($busyPort)
            continue
        }
        foreach ($ownerId in $ownerIds) {
            if (Test-IsOwnAppProcess -ProcessId $ownerId) {
                if (-not $ownProcessIds.Contains($ownerId)) {
                    $ownProcessIds.Add($ownerId)
                }
            }
            else {
                $ownerName = '(khong ro)'
                $ownerProcess = Get-Process -Id $ownerId -ErrorAction SilentlyContinue
                if ($null -ne $ownerProcess) {
                    $ownerName = $ownerProcess.ProcessName
                }
                $foreignOwners.Add(("cong " + $busyPort + " bi chiem boi " + $ownerName + " (PID " + $ownerId + ")"))
            }
        }
    }

    if ($foreignOwners.Count -gt 0 -or $unattributedPorts.Count -gt 0) {
        foreach ($foreignOwner in $foreignOwners) {
            Write-Fail $foreignOwner
        }
        foreach ($unattributedPort in $unattributedPorts) {
            Write-Fail ("Cong " + $unattributedPort + " dang bi chiem boi tien trinh khong xac dinh duoc (khong thuoc D:\BTL).")
        }
        Write-Fail "Hay tat ung dung dang dung cong nay (Sidecar=8001, Web=5000, llama-server=8081) roi chay lai."
        exit 1
    }

    Write-Step "Phat hien phien cu con sot - dang tu dong don sach (khoi phuc am luong pycaw)..."
    $null = Invoke-HttpPost -Url $SessionStopUrl
    foreach ($ownProcessId in $ownProcessIds) {
        # cmd.exe owns the `>`/`2>&1` redirection so taskkill stderr (e.g. an
        # access-denied conhost child) can never become a terminating PowerShell error.
        $taskkillCommand = 'taskkill.exe /PID ' + $ownProcessId + ' /T /F >nul 2>&1'
        $null = & cmd.exe /d /c $taskkillCommand
        Start-Sleep -Milliseconds 150
    }

    $portsReleased = Wait-PortsFree -Ports ([int[]]$busyPorts.ToArray()) -TimeoutSeconds 8
    if (-not $portsReleased) {
        foreach ($ownProcessId in $ownProcessIds) {
            Stop-Process -Id $ownProcessId -Force -ErrorAction SilentlyContinue
        }
        $portsReleased = Wait-PortsFree -Ports ([int[]]$busyPorts.ToArray()) -TimeoutSeconds 4
    }
    if (-not $portsReleased) {
        Write-Fail "Khong giai phong duoc cac cong cu sau 8 giay. Hay chay stop_interpreter.bat roi thu lai."
        exit 1
    }
    Write-Warn "Phat hien phien cu con sot -> da tu dong don sach de khoi dong lai."
}
Write-Ok "Python venv, 4 engine, .NET SDK va 3 cong (8001/5000/8081) deu san sang."

if (-not (Test-Path -LiteralPath $LogDir)) {
    $null = New-Item -ItemType Directory -Path $LogDir -Force
}

$exitCode = 0
$smokeVerified = $false
$sidecarProcess = $null
$webProcess = $null
$previousSidecarBaseUrl = $env:Sidecar__BaseUrl
$previousAspNetEnvironment = $env:ASPNETCORE_ENVIRONMENT

try {
    # ----------------------------------------------------------------------------------
    # Step 2 - Build Blazor Web Release when the DLL is missing or -SkipBuild is absent
    # ----------------------------------------------------------------------------------
    $needBuild = (-not (Test-Path -LiteralPath $WebDll)) -or (-not $SkipBuild)
    if ($needBuild) {
        Write-Step "Buoc 2/4: Build C# .NET 8.0 Blazor Web (Release, -nologo)"
        Push-Location -LiteralPath $WebRoot
        try {
            $buildOutput = & dotnet build $SolutionPath --configuration Release --nologo 2>&1
            $buildExitCode = $LASTEXITCODE
        }
        finally {
            Pop-Location
        }
        $buildOutput | Set-Content -LiteralPath $BuildLog -Encoding UTF8
        if ($buildExitCode -ne 0) {
            $tail = (@($buildOutput) | Select-Object -Last 25) -join [Environment]::NewLine
            throw ("Build that bai (exit code " + $buildExitCode + "). 25 dong cuoi:" + [Environment]::NewLine + $tail)
        }
        Write-Ok "Build Release thanh cong (log: logs\build.log)."
    }
    else {
        Write-Step "Buoc 2/4: Bo qua build (-SkipBuild) - dung DLL Release da co."
    }
    if (-not (Test-Path -LiteralPath $WebDll)) {
        throw ("Khong tim thay DLL Release sau khi build: " + $WebDll)
    }

    # ----------------------------------------------------------------------------------
    # Step 3 - Python AI Engine Sidecar (FastAPI :8001 + llama-server :8081)
    # ----------------------------------------------------------------------------------
    Write-Step ("Buoc 3/4: Khoi dong Python AI Engine Sidecar (127.0.0.1:" + $SidecarPort + ")")
    $env:PYTHONUNBUFFERED = '1'
    $sidecarArguments = @(
        '-m', 'uvicorn', 'app.main:app',
        '--app-dir', $SidecarDir,
        '--host', '127.0.0.1',
        '--port', [string]$SidecarPort,
        '--log-level', 'info'
    )
    $sidecarProcess = Start-Process -FilePath $VenvPython -ArgumentList $sidecarArguments `
        -WorkingDirectory $RepoRoot -PassThru -WindowStyle Hidden `
        -RedirectStandardOutput $SidecarOutLog -RedirectStandardError $SidecarErrLog
    Write-Host ("    Sidecar PID: " + $sidecarProcess.Id + " | log: logs\sidecar.out.log")

    $health = Wait-SidecarReady -Process $sidecarProcess -TimeoutSeconds $StartupTimeoutSeconds
    Write-Ok "Sidecar OK: /api/health status=ok, llamaServerReady=True (4 engine da nap)."

    $asrLabel = '(khong ro)'
    $mtLabel = '(khong ro)'
    $ttsViLabel = '(khong ro)'
    $ttsEnZhLabel = '(khong ro)'
    $healthNames = @($health.PSObject.Properties.Name)
    if ($healthNames -contains 'loadedModels') {
        $models = $health.loadedModels
        $modelNames = @($models.PSObject.Properties.Name)
        if ($modelNames -contains 'asr' -and $null -ne $models.asr) { $asrLabel = [string]$models.asr }
        if ($modelNames -contains 'mt' -and $null -ne $models.mt) { $mtLabel = [string]$models.mt }
        if ($modelNames -contains 'ttsVi' -and $null -ne $models.ttsVi) { $ttsViLabel = [string]$models.ttsVi }
        if ($modelNames -contains 'ttsEnZh' -and $null -ne $models.ttsEnZh) { $ttsEnZhLabel = [string]$models.ttsEnZh }
    }
    Write-Host ("    ASR=" + $asrLabel + " | MT=" + $mtLabel + " | TTS-VI=" + $ttsViLabel + " | TTS-EN/ZH=" + $ttsEnZhLabel)

    # ----------------------------------------------------------------------------------
    # Step 4 - C# .NET 8.0 Blazor Cockpit (:5000) from the built DLL (no `dotnet run` wrapper)
    # ----------------------------------------------------------------------------------
    Write-Step ("Buoc 4/4: Khoi dong C# Blazor Cockpit (http://localhost:" + $WebPort + ")")
    $env:Sidecar__BaseUrl = "http://127.0.0.1:$SidecarPort"
    $env:ASPNETCORE_ENVIRONMENT = 'Production'
    # Kestrel expands `http://localhost:<port>` to BOTH loopback endpoints (127.0.0.1 + ::1).
    # Passing `localhost` AND `127.0.0.1` in the same `--urls` list binds 127.0.0.1 twice and
    # fails with "address already in use" (verified on this workstation), so the launcher
    # requests `localhost` only: it still serves http://localhost:5000 AND http://127.0.0.1:5000.
    $webArguments = @(
        $WebDll,
        '--urls', "http://localhost:$WebPort"
    )
    $webProcess = Start-Process -FilePath $dotnetCommand.Source -ArgumentList $webArguments `
        -WorkingDirectory $WebProjectDir -PassThru -WindowStyle Hidden `
        -RedirectStandardOutput $WebOutLog -RedirectStandardError $WebErrLog
    Write-Host ("    Web PID: " + $webProcess.Id + " | log: logs\web.out.log")

    $null = Wait-HttpOk -Url $WebHomeUrl -Process $webProcess -TimeoutSeconds $StartupTimeoutSeconds -Label 'Blazor Cockpit'
    Write-Ok ("Blazor Cockpit OK: " + $WebHomeUrl + " -> HTTP 200.")

    if ($SmokeTest) {
        $exportResult = Invoke-HttpGet -Url $WebExportUrl
        if ($exportResult.StatusCode -ne 200) {
            throw ("Kiem tra proxy xuat bien ban that bai: " + $WebExportUrl + " -> HTTP " + $exportResult.StatusCode + ". Body: " + $exportResult.Body)
        }
        $smokeVerified = $true
        Write-Host ("LAUNCHER_SMOKE_MODELS | ASR=" + $asrLabel + " | MT=" + $mtLabel + " | TTS-VI=" + $ttsViLabel + " | TTS-EN/ZH=" + $ttsEnZhLabel)
    }
    else {
        if (-not $NoBrowser) {
            Write-Step ("Mo trinh duyet: " + $WebHomeUrl)
            Start-Process $WebHomeUrl | Out-Null
        }
        Write-Host ""
        Write-Host "==============================================================" -ForegroundColor DarkCyan
        Write-Host "  HE THONG DANG CHAY - SAN SANG PHIEN DICH" -ForegroundColor Green
        Write-Host ("  Web Cockpit : " + $WebHomeUrl)
        Write-Host ("  AI Engine   : http://127.0.0.1:" + $SidecarPort + "  (llama-server :" + $LlamaPort + ")")
        Write-Host "  Tai nghe + chon nguon am thanh trong Cockpit de bat dau."
        Write-Host "  Nhan Ctrl+C de tat an toan (khoi phuc am luong, 0 zombie)."
        Write-Host "==============================================================" -ForegroundColor DarkCyan
        Write-Host ""

        while ($true) {
            Start-Sleep -Milliseconds 1000
            if ($webProcess.HasExited) {
                throw ("Blazor Cockpit da dung (exit code " + $webProcess.ExitCode + "). Xem logs\web.err.log.")
            }
            if ($sidecarProcess.HasExited) {
                throw ("Sidecar da dung (exit code " + $sidecarProcess.ExitCode + "). Xem logs\sidecar.err.log.")
            }
        }
    }
}
catch {
    $exitCode = 1
    Write-Fail $_.Exception.Message
    if ($null -ne $sidecarProcess -and -not $sidecarProcess.HasExited) {
        Write-Warn ("20 dong cuoi sidecar.err.log:" + [Environment]::NewLine + (Get-LogTail -Path $SidecarErrLog -Lines 20))
    }
    if ($null -ne $webProcess -and -not $webProcess.HasExited) {
        Write-Warn ("20 dong cuoi web.err.log:" + [Environment]::NewLine + (Get-LogTail -Path $WebErrLog -Lines 20))
    }
}
finally {
    # ----------------------------------------------------------------------------------
    # Step 5 - Guaranteed cleanup: session stop -> web tree -> sidecar tree -> 0 zombie
    # ----------------------------------------------------------------------------------
    $ErrorActionPreference = 'Continue'
    Write-Step "Don dep: dung phien (khoi phuc am luong) va tat toan bo tien trinh..."

    $sessionStopped = Invoke-HttpPost -Url $SessionStopUrl
    if ($sessionStopped) {
        Write-Host "    Da goi /api/session/stop (khoi phuc am luong pycaw)."
    }
    else {
        Write-Host "    /api/session/stop khong phan hoi (Sidecar co the da dung) - tiep tuc don dep."
    }

    if ($null -ne $webProcess) {
        Stop-ProcessTree -Process $webProcess -Label 'Web Cockpit'
    }
    if ($null -ne $sidecarProcess) {
        Stop-ProcessTree -Process $sidecarProcess -Label 'Sidecar'
    }

    # llama-server.exe is a child of the Sidecar (Win32 Job Object kill-on-close);
    # force-kill any survivor so the workstation never keeps GPU VRAM allocated.
    $llamaDeadline = (Get-Date).AddSeconds(10)
    while ((Get-Date) -lt $llamaDeadline) {
        if (@(Get-Process -Name 'llama-server' -ErrorAction SilentlyContinue).Count -eq 0) {
            break
        }
        Start-Sleep -Milliseconds 500
    }
    $strayLlama = @(Get-Process -Name 'llama-server' -ErrorAction SilentlyContinue)
    if ($strayLlama.Count -gt 0) {
        Write-Warn ("Con " + $strayLlama.Count + " tien trinh llama-server.exe - dang tat cuong che.")
        $strayLlama | Stop-Process -Force -ErrorAction SilentlyContinue
        Start-Sleep -Milliseconds 500
    }

    $portsFree = Wait-PortsFree -Ports @($SidecarPort, $WebPort) -TimeoutSeconds 10
    $leftoverLlama = @(Get-Process -Name 'llama-server' -ErrorAction SilentlyContinue).Count
    $leftoverWeb = 0
    if ($null -ne $webProcess) {
        if ($null -ne (Get-Process -Id $webProcess.Id -ErrorAction SilentlyContinue)) {
            $leftoverWeb = 1
        }
    }

    if ($null -ne $script:HttpClient) {
        $script:HttpClient.Dispose()
    }
    $env:Sidecar__BaseUrl = $previousSidecarBaseUrl
    $env:ASPNETCORE_ENVIRONMENT = $previousAspNetEnvironment

    if ($SmokeTest) {
        Write-Host ("LAUNCHER_SMOKE_CLEANUP | LlamaProcesses=" + $leftoverLlama + " | WebProcesses=" + $leftoverWeb + " | PortsFree=" + $portsFree)
    }

    if ($leftoverLlama -gt 0 -or $leftoverWeb -gt 0 -or (-not $portsFree)) {
        $exitCode = 1
        Write-Fail ("Don dep chua sach (llama=" + $leftoverLlama + ", web=" + $leftoverWeb + ", portsFree=" + $portsFree + ").")
    }
    else {
        Write-Ok "Da tat sach: 0 llama-server, 0 Web, cong 8001/5000 da giai phong."
    }
}

if ($SmokeTest -and $smokeVerified -and $exitCode -eq 0) {
    Write-Host "LAUNCHER_SMOKE_PASS | Sidecar=OK | LlamaReady=True | Web=200 | ExportProxy=200" -ForegroundColor Green
}

exit $exitCode
