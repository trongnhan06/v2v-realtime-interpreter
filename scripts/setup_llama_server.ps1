param(
    [string]$InstallDir = "D:\BTL\models\llama-bin",
    [string]$ReleaseTag = "",
    [switch]$Force
)

# Downloads and verifies the official prebuilt Windows x64 CUDA build of the
# llama.cpp server (llama-server.exe + CUDA runtime DLLs) into a git-ignored
# folder, so the MT engine can run as an isolated process without a local CUDA
# Toolkit or a C++ toolchain.
#
#   powershell -ExecutionPolicy Bypass -File scripts\setup_llama_server.ps1 [-ReleaseTag b13171] [-Force]
#
# The script is idempotent: when llama-server.exe already exists and --version
# succeeds, it leaves without downloading anything. A clean run ends with exit
# code 0 after --version and --list-devices both exit 0 and a CUDA (NVIDIA)
# device is enumerated.

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$RepoApiRoot = "https://api.github.com/repos/ggml-org/llama.cpp"
$UserAgent = "v2v-realtime-interpreter-setup"
# CUDA 12.4 is the build the Python stack's CUDA 12 runtime wheels match.
$PreferredCudaVersion = "12.4"
$ServerExe = Join-Path $InstallDir "llama-server.exe"
$ReleaseInfoPath = Join-Path $InstallDir "release_info.json"

function Invoke-GitHubApi {
    param([string]$Uri)
    $headers = @{ "User-Agent" = $UserAgent; "Accept" = "application/vnd.github+json" }
    Invoke-RestMethod -Uri $Uri -Headers $headers -TimeoutSec 60
}

function Invoke-LlamaServer {
    param([string[]]$LlamaArgs)
    # PowerShell 5.1 turns native stderr lines into terminating errors while
    # $ErrorActionPreference is "Stop", so relax it for the duration of the call.
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $lines = & $ServerExe @LlamaArgs 2>&1 | ForEach-Object { "$_" }
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previous
    }
    [pscustomobject]@{ ExitCode = $code; Text = ($lines -join "`n") }
}

function Get-DriverCudaVersion {
    # Highest CUDA version the installed NVIDIA driver supports. Recent drivers
    # label it "CUDA UMD Version", older ones "CUDA Version".
    $smi = Get-Command nvidia-smi -ErrorAction SilentlyContinue
    if (-not $smi) { return $null }
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $banner = (& $smi.Source 2>&1 | ForEach-Object { "$_" }) -join "`n"
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previous
    }
    if ($code -ne 0) { return $null }
    $match = [regex]::Match($banner, "CUDA(?:\s+UMD)? Version:\s*(\d+)\.(\d+)")
    if (-not $match.Success) { return $null }
    [version]($match.Groups[1].Value + "." + $match.Groups[2].Value)
}

function Select-CudaAssetPair {
    param($Release)
    # Server archive: "<prefix>-bin-win-cuda-<major>.<minor>-x64.zip", never the
    # "cudart-" one. Its runtime archive is "cudart-llama-bin-win-cuda-<same>-x64.zip".
    $serverPattern = "^(?!cudart-).+-bin-win-cuda-(\d+)\.(\d+)-x64\.zip$"
    $cudartPattern = "^cudart-llama-bin-win-cuda-(\d+)\.(\d+)-x64\.zip$"
    $servers = @{}
    $cudarts = @{}
    foreach ($asset in @($Release.assets)) {
        $serverMatch = [regex]::Match($asset.name, $serverPattern)
        if ($serverMatch.Success) {
            $servers[($serverMatch.Groups[1].Value + "." + $serverMatch.Groups[2].Value)] = $asset
            continue
        }
        $cudartMatch = [regex]::Match($asset.name, $cudartPattern)
        if ($cudartMatch.Success) {
            $cudarts[($cudartMatch.Groups[1].Value + "." + $cudartMatch.Groups[2].Value)] = $asset
        }
    }
    $pairs = @()
    foreach ($cudaVersion in @($servers.Keys)) {
        if ($cudarts.ContainsKey($cudaVersion)) {
            $pairs += [pscustomobject]@{
                Version = [version]$cudaVersion
                Server = $servers[$cudaVersion]
                Cudart = $cudarts[$cudaVersion]
            }
        }
    }
    if ($pairs.Count -eq 0) { return $null }

    $driverVersion = Get-DriverCudaVersion
    if ($driverVersion) {
        $compatible = @($pairs | Where-Object { $_.Version -le $driverVersion })
        if ($compatible.Count -eq 0) {
            $names = ($pairs | ForEach-Object { $_.Version.ToString() }) -join ", "
            throw "This release only ships CUDA $names builds, which exceed the CUDA $($driverVersion.ToString()) level of the installed NVIDIA driver."
        }
    } else {
        Write-Warning "[llama-server] The NVIDIA driver's CUDA level is unknown; picking the highest available CUDA build."
        $compatible = $pairs
    }
    $preferred = @($compatible | Where-Object { $_.Version -eq [version]$PreferredCudaVersion })
    if ($preferred.Count -gt 0) { return $preferred[0] }
    @($compatible | Sort-Object -Property Version -Descending)[0]
}

function Save-ReleaseAsset {
    param($Asset, [string]$Destination)
    $sizeMb = [math]::Round($Asset.size / 1MB, 1)
    Write-Host "[llama-server] Downloading $($Asset.name) ($sizeMb MB) ..."
    Invoke-WebRequest -Uri $Asset.browser_download_url -OutFile $Destination -UseBasicParsing -Headers @{ "User-Agent" = $UserAgent } -TimeoutSec 1800
    $downloaded = (Get-Item $Destination).Length
    if ($downloaded -ne $Asset.size) {
        throw "Download of '$($Asset.name)' is incomplete: expected $($Asset.size) bytes but received $downloaded."
    }
    $hash = (Get-FileHash -Path $Destination -Algorithm SHA256).Hash
    Write-Host "[llama-server]   size verified ($downloaded bytes), sha256 $hash"
}

# --- 1. Idempotent early exit ---------------------------------------------------
$healthy = $false
$installedTag = "unknown"
if ((Test-Path $ServerExe) -and -not $Force) {
    $probe = Invoke-LlamaServer @("--version")
    if ($probe.ExitCode -eq 0) {
        $healthy = $true
        if (Test-Path $ReleaseInfoPath) {
            $releaseInfo = Get-Content $ReleaseInfoPath -Raw | ConvertFrom-Json
            $installedTag = $releaseInfo.tag
            Get-Content $ReleaseInfoPath -Raw | Write-Host
        }
        Write-Host "[llama-server] Already installed and healthy at '$ServerExe' (release $installedTag; use -Force to reinstall)."
    } else {
        Write-Warning "[llama-server] Existing '$ServerExe' failed --version (exit code $($probe.ExitCode)); reinstalling."
    }
}

if (-not $healthy) {
    # --- 2. + 3. Resolve the release and the CUDA asset pair --------------------
    if ($ReleaseTag) {
        $release = Invoke-GitHubApi "$RepoApiRoot/releases/tags/$ReleaseTag"
        $pair = Select-CudaAssetPair $release
        if (-not $pair) {
            throw "Release '$ReleaseTag' has no matching Windows x64 CUDA server and cudart assets."
        }
        Write-Host "[llama-server] Using requested release '$($release.tag_name)' ($RepoApiRoot/releases/tags/$ReleaseTag)."
    } else {
        $release = Invoke-GitHubApi "$RepoApiRoot/releases/latest"
        $pair = Select-CudaAssetPair $release
        if ($pair) {
            Write-Host "[llama-server] Using latest stable release '$($release.tag_name)' ($RepoApiRoot/releases/latest)."
        } else {
            # Every b<N> build is published as a pre-release, so "latest" can be a
            # stable tag that ships no binaries. Fall back to the newest build.
            Write-Host "[llama-server] Latest stable release '$($release.tag_name)' ships no Windows x64 CUDA assets; scanning the newest build releases."
            $builds = Invoke-GitHubApi "$RepoApiRoot/releases?per_page=30"
            $builds = @($builds | Where-Object { -not $_.draft } | Sort-Object -Property @{ Expression = { [DateTime]$_.published_at } } -Descending)
            foreach ($build in $builds) {
                $buildPair = Select-CudaAssetPair $build
                if ($buildPair) {
                    $release = $build
                    $pair = $buildPair
                    break
                }
            }
            if (-not $pair) {
                throw "None of the 30 newest releases carries a Windows x64 CUDA server and cudart asset pair."
            }
            Write-Host "[llama-server] Using newest build release '$($release.tag_name)' (published $($release.published_at); $RepoApiRoot/releases?per_page=30)."
        }
    }
    $driverVersion = Get-DriverCudaVersion
    $installedTag = $release.tag_name
    Write-Host "[llama-server] Selected server asset : $($pair.Server.name)"
    Write-Host "[llama-server] Selected cudart asset : $($pair.Cudart.name)"
    Write-Host "[llama-server] NVIDIA driver CUDA level: $(if ($driverVersion) { $driverVersion.ToString() } else { 'unknown' }) (preferred build: CUDA $PreferredCudaVersion)"

    # --- 4. Download, extract, record -------------------------------------------
    $tempRoot = Join-Path ([IO.Path]::GetTempPath()) ("llama-setup-" + [Guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Path $tempRoot -Force | Out-Null
    try {
        $serverZip = Join-Path $tempRoot $pair.Server.name
        $cudartZip = Join-Path $tempRoot $pair.Cudart.name
        Save-ReleaseAsset $pair.Server $serverZip
        Save-ReleaseAsset $pair.Cudart $cudartZip

        New-Item -ItemType Directory -Path $InstallDir -Force | Out-Null
        if ($Force) {
            # Drop the previous distribution's binaries so no stale DLL survives.
            Get-ChildItem -Path $InstallDir -File | Where-Object { $_.Extension -eq ".exe" -or $_.Extension -eq ".dll" } | Remove-Item -Force
        }
        Write-Host "[llama-server] Extracting into '$InstallDir' ..."
        Expand-Archive -Path $serverZip -DestinationPath $InstallDir -Force
        Expand-Archive -Path $cudartZip -DestinationPath $InstallDir -Force
        if (-not (Test-Path $ServerExe)) {
            throw "Extraction finished but '$ServerExe' is missing; the archive layout of '$($pair.Server.name)' is unexpected."
        }
        $releaseInfo = [ordered]@{
            tag = $release.tag_name
            server_asset = $pair.Server.name
            cudart_asset = $pair.Cudart.name
            installed_at = (Get-Date).ToString("yyyy-MM-ddTHH:mm:ssK")
        }
        $releaseJson = ($releaseInfo | ConvertTo-Json) + "`n"
        [IO.File]::WriteAllText($ReleaseInfoPath, $releaseJson, (New-Object System.Text.UTF8Encoding($false)))
    } finally {
        if (Test-Path $tempRoot) { Remove-Item -Path $tempRoot -Recurse -Force }
    }
}

# --- 5. Verify ------------------------------------------------------------------
if (-not (Test-Path $ServerExe)) {
    throw "llama-server.exe was not found at '$ServerExe'."
}
$version = Invoke-LlamaServer @("--version")
if ($version.ExitCode -ne 0) {
    throw "llama-server.exe --version failed (exit code $($version.ExitCode)): $($version.Text)"
}
Write-Host "[llama-server] --version (exit $($version.ExitCode)): $($version.Text)"
$devices = Invoke-LlamaServer @("--list-devices")
if ($devices.ExitCode -ne 0) {
    throw "llama-server.exe --list-devices failed (exit code $($devices.ExitCode)): $($devices.Text)"
}
Write-Host "[llama-server] --list-devices (exit $($devices.ExitCode)):"
Write-Host $devices.Text
# A CUDA GPU line reads "CUDA0: NVIDIA GeForce ..." (older builds prefix it with
# "Device 0: "); devices of other backends carry no CUDA tag.
$cudaDevicePattern = '^\s*(?:Device\s+\d+:\s*)?CUDA\d*\s*:\s*\S'
$cudaDeviceLines = @($devices.Text -split "`n" | Where-Object { $_ -match $cudaDevicePattern })
if ($cudaDeviceLines.Count -eq 0) {
    throw "llama-server.exe enumerates no CUDA device. Check the GPU driver and the installed build."
}
Write-Host "[llama-server] CUDA device(s) enumerated: $($cudaDeviceLines.Count)"
Write-Host "[llama-server] SUCCESS: CUDA device detected by '$ServerExe' (release $installedTag)."
