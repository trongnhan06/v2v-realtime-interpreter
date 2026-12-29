param(
    [switch]$Force
)

# Idempotent downloader for the local CPU (0.00 MB VRAM) world-language TTS and
# diarization ONNX assets used by Phase 13 (ADR-012). PowerShell 5.1 compatible.
Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$ProgressPreference = "SilentlyContinue"

$RepoRoot = Split-Path -Parent $PSScriptRoot
$ModelsDir = Join-Path $RepoRoot "models"
$DiarizationDir = Join-Path $ModelsDir "diarization"
$TtsDir = Join-Path $ModelsDir "tts"
$TempDir = Join-Path ([System.IO.Path]::GetTempPath()) "v2v-world-models"
$ReleaseBase = "https://github.com/k2-fsa/sherpa-onnx/releases/download"
$VenvPython = Join-Path $RepoRoot ".venv\Scripts\python.exe"
$TarExe = Join-Path $env:SystemRoot "System32\tar.exe"

New-Item -ItemType Directory -Force -Path $DiarizationDir, $TtsDir, $TempDir | Out-Null
$Results = New-Object System.Collections.ArrayList

function New-AssetResult {
    param(
        [string]$Language,
        [string]$Asset,
        [string]$Status,
        [string]$Target,
        [bool]$Valid
    )
    return [pscustomobject]@{
        language = $Language
        asset    = $Asset
        status   = $Status
        target   = $Target
        valid    = $Valid
    }
}

function Invoke-Download {
    param([string]$Url, [string]$Destination)
    $lastError = $null
    for ($attempt = 1; $attempt -le 2; $attempt++) {
        try {
            Invoke-WebRequest -UseBasicParsing -Uri $Url -OutFile $Destination -TimeoutSec 600
            if ((Test-Path -LiteralPath $Destination) -and ((Get-Item -LiteralPath $Destination).Length -gt 0)) {
                return
            }
            throw "Downloaded file is empty: $Url"
        } catch {
            $lastError = $_
            if ($attempt -lt 2) {
                Start-Sleep -Seconds 2
            }
        }
    }
    throw $lastError
}

function Expand-Bzip2Tar {
    param([string]$Archive, [string]$Destination)
    $extracted = $false
    if (Test-Path -LiteralPath $TarExe) {
        & $TarExe -xjf $Archive -C $Destination
        if ($LASTEXITCODE -eq 0) {
            $extracted = $true
        }
    }
    if (-not $extracted) {
        if (-not (Test-Path -LiteralPath $VenvPython)) {
            throw "tar.exe extraction failed and $VenvPython is missing"
        }
        & $VenvPython -c "import sys, tarfile; tarfile.open(sys.argv[1], 'r:bz2').extractall(sys.argv[2], filter='data')" $Archive $Destination
        if ($LASTEXITCODE -ne 0) {
            throw "Python tarfile extraction failed for $Archive"
        }
    }
}

function Test-VitsModelDir {
    param([string]$Directory)
    if (-not (Test-Path -LiteralPath $Directory)) {
        return $false
    }
    $onnxFiles = @(Get-ChildItem -LiteralPath $Directory -Filter "*.onnx" -File -ErrorAction SilentlyContinue)
    if ($onnxFiles.Count -lt 1) {
        return $false
    }
    $tokens = Join-Path $Directory "tokens.txt"
    if (-not (Test-Path -LiteralPath $tokens)) {
        return $false
    }
    $espeak = Join-Path $Directory "espeak-ng-data"
    $lexicon = Join-Path $Directory "lexicon.txt"
    return ((Test-Path -LiteralPath $espeak) -or (Test-Path -LiteralPath $lexicon))
}

function Get-AssetBaseName {
    param([string]$AssetName)
    $name = [System.IO.Path]::GetFileNameWithoutExtension($AssetName)
    if ($name.EndsWith(".tar")) {
        $name = $name.Substring(0, $name.Length - 4)
    }
    return $name
}

function Install-VitsTarball {
    param(
        [string]$Language,
        [string]$AssetName,
        [string]$ReleaseTag,
        [string]$TargetParent
    )
    $baseName = Get-AssetBaseName -AssetName $AssetName
    $targetDir = Join-Path $TargetParent $baseName
    $alreadyValid = Test-VitsModelDir -Directory $targetDir
    if ($alreadyValid -and (-not $Force)) {
        [void]$Results.Add((New-AssetResult -Language $Language -Asset $AssetName -Status "skipped (valid)" -Target $targetDir -Valid $true))
        return
    }
    if ($Force -and (Test-Path -LiteralPath $targetDir)) {
        Remove-Item -LiteralPath $targetDir -Recurse -Force
    }
    $url = "$ReleaseBase/$ReleaseTag/$AssetName"
    $archive = Join-Path $TempDir $AssetName
    try {
        Invoke-Download -Url $url -Destination $archive
        Expand-Bzip2Tar -Archive $archive -Destination $TargetParent
    } finally {
        if (Test-Path -LiteralPath $archive) {
            Remove-Item -LiteralPath $archive -Force -ErrorAction SilentlyContinue
        }
    }
    $valid = Test-VitsModelDir -Directory $targetDir
    $status = if ($valid) { "downloaded" } else { "invalid" }
    [void]$Results.Add((New-AssetResult -Language $Language -Asset $AssetName -Status $status -Target $targetDir -Valid $valid))
}

function Install-DirectFile {
    param(
        [string]$Language,
        [string]$AssetName,
        [string]$ReleaseTag,
        [string]$TargetDir,
        [long]$MinBytes
    )
    $targetPath = Join-Path $TargetDir $AssetName
    $alreadyValid = (Test-Path -LiteralPath $targetPath) -and ((Get-Item -LiteralPath $targetPath).Length -gt $MinBytes)
    if ($alreadyValid -and (-not $Force)) {
        [void]$Results.Add((New-AssetResult -Language $Language -Asset $AssetName -Status "skipped (valid)" -Target $targetPath -Valid $true))
        return
    }
    if ($Force -and (Test-Path -LiteralPath $targetPath)) {
        Remove-Item -LiteralPath $targetPath -Force
    }
    $url = "$ReleaseBase/$ReleaseTag/$AssetName"
    $partFile = Join-Path $TempDir ($AssetName + ".part")
    try {
        Invoke-Download -Url $url -Destination $partFile
        Move-Item -LiteralPath $partFile -Destination $targetPath -Force
    } finally {
        if (Test-Path -LiteralPath $partFile) {
            Remove-Item -LiteralPath $partFile -Force -ErrorAction SilentlyContinue
        }
    }
    $valid = (Test-Path -LiteralPath $targetPath) -and ((Get-Item -LiteralPath $targetPath).Length -gt $MinBytes)
    $status = if ($valid) { "downloaded" } else { "invalid" }
    [void]$Results.Add((New-AssetResult -Language $Language -Asset $AssetName -Status $status -Target $targetPath -Valid $valid))
}

function Test-KoreanOfflineTts {
    param([string]$Directory)
    if (-not (Test-Path -LiteralPath $VenvPython)) {
        Write-Host "[WARN] .venv python is missing; skipping Korean OfflineTts validation"
        return $true
    }
    $code = @'
import sys
from pathlib import Path
import sherpa_onnx

root = Path(sys.argv[1])
onnx_files = sorted(p for p in root.glob('*.onnx') if p.is_file())
if not onnx_files:
    raise SystemExit('no .onnx found in ' + str(root))
model = onnx_files[0]
tokens = root / 'tokens.txt'
data_dir = root / 'espeak-ng-data'
lexicon = root / 'lexicon.txt'
vits_kwargs = {'model': str(model), 'tokens': str(tokens)}
if data_dir.is_dir():
    vits_kwargs['data_dir'] = str(data_dir)
if lexicon.is_file():
    vits_kwargs['lexicon'] = str(lexicon)
vits = sherpa_onnx.OfflineTtsVitsModelConfig(**vits_kwargs)
model_config = sherpa_onnx.OfflineTtsModelConfig(vits=vits, num_threads=1, provider='cpu')
config = sherpa_onnx.OfflineTtsConfig(model=model_config, max_num_sentences=1)
if not config.validate():
    raise SystemExit('invalid Korean sherpa-onnx TTS configuration')
tts = sherpa_onnx.OfflineTts(config)
num_speakers = int(getattr(tts, 'num_speakers', 0))
print('korean_tts_ok model=%s num_speakers=%d' % (model.name, num_speakers))
'@
    $validationOutput = & $VenvPython -c $code $Directory
    $validationExit = $LASTEXITCODE
    if ($validationOutput) {
        Write-Host (($validationOutput | Out-String).Trim())
    }
    if ($validationExit -ne 0) {
        Write-Host "[WARN] Korean OfflineTts validation failed (exit $validationExit)"
        return $false
    }
    Write-Host "[OK] Korean OfflineTts validated on CPU"
    return $true
}

$exitCode = 0
try {
    # 1. Diarization: pyannote segmentation 3.0 (tar.bz2) + 3D-Speaker embedding (direct .onnx)
    $pyannoteBase = "sherpa-onnx-pyannote-segmentation-3-0"
    $pyannoteDir = Join-Path $DiarizationDir $pyannoteBase
    $pyannoteModel = Join-Path $pyannoteDir "model.onnx"
    $pyannoteValid = (Test-Path -LiteralPath $pyannoteModel) -and ((Get-Item -LiteralPath $pyannoteModel).Length -gt 1MB)
    if ($pyannoteValid -and (-not $Force)) {
        [void]$Results.Add((New-AssetResult -Language "diarization" -Asset "$pyannoteBase.tar.bz2" -Status "skipped (valid)" -Target $pyannoteModel -Valid $true))
    } else {
        if ($Force -and (Test-Path -LiteralPath $pyannoteDir)) {
            Remove-Item -LiteralPath $pyannoteDir -Recurse -Force
        }
        $archive = Join-Path $TempDir "$pyannoteBase.tar.bz2"
        try {
            Invoke-Download -Url "$ReleaseBase/speaker-segmentation-models/$pyannoteBase.tar.bz2" -Destination $archive
            Expand-Bzip2Tar -Archive $archive -Destination $DiarizationDir
        } finally {
            if (Test-Path -LiteralPath $archive) {
                Remove-Item -LiteralPath $archive -Force -ErrorAction SilentlyContinue
            }
        }
        $pyannoteValid = (Test-Path -LiteralPath $pyannoteModel) -and ((Get-Item -LiteralPath $pyannoteModel).Length -gt 1MB)
        [void]$Results.Add((New-AssetResult -Language "diarization" -Asset "$pyannoteBase.tar.bz2" -Status $(if ($pyannoteValid) { "downloaded" } else { "invalid" }) -Target $pyannoteModel -Valid $pyannoteValid))
    }

    Install-DirectFile -Language "diarization" -AssetName "3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx" -ReleaseTag "speaker-recongition-models" -TargetDir $DiarizationDir -MinBytes 10MB

    # 2. World CPU TTS (Piper VITS) for fr, de, es, it, ru + Korean mimic3 VITS.
    # Exact Korean asset chosen from the release API: vits-mms-kor does not exist;
    # vits-mimic3-ko_KO-kss_low.tar.bz2 is the verified Korean VITS package.
    Install-VitsTarball -Language "fr" -AssetName "vits-piper-fr_FR-siwis-medium.tar.bz2" -ReleaseTag "tts-models" -TargetParent $TtsDir
    Install-VitsTarball -Language "de" -AssetName "vits-piper-de_DE-thorsten-medium.tar.bz2" -ReleaseTag "tts-models" -TargetParent $TtsDir
    Install-VitsTarball -Language "es" -AssetName "vits-piper-es_ES-davefx-medium.tar.bz2" -ReleaseTag "tts-models" -TargetParent $TtsDir
    Install-VitsTarball -Language "it" -AssetName "vits-piper-it_IT-paola-medium.tar.bz2" -ReleaseTag "tts-models" -TargetParent $TtsDir
    Install-VitsTarball -Language "ru" -AssetName "vits-piper-ru_RU-irina-medium.tar.bz2" -ReleaseTag "tts-models" -TargetParent $TtsDir
    Install-VitsTarball -Language "ko" -AssetName "vits-mimic3-ko_KO-kss_low.tar.bz2" -ReleaseTag "tts-models" -TargetParent $TtsDir

    # 3. Japanese reuses the already-present Kokoro multi-lang v1.0 model (never re-downloaded).
    $kokoroModel = Join-Path $TtsDir "kokoro-multi-lang-v1_0\model.onnx"
    $kokoroValid = Test-Path -LiteralPath $kokoroModel
    [void]$Results.Add((New-AssetResult -Language "ja" -Asset "kokoro-multi-lang-v1_0 (existing)" -Status $(if ($kokoroValid) { "present" } else { "missing" }) -Target $kokoroModel -Valid $kokoroValid))

    # 4. Validate the Korean model by instantiating sherpa_onnx.OfflineTts (CPU only).
    $koreanDir = Join-Path $TtsDir "vits-mimic3-ko_KO-kss_low"
    if (Test-Path -LiteralPath $koreanDir) {
        $koreanValidated = Test-KoreanOfflineTts -Directory $koreanDir
        if (-not $koreanValidated) {
            $exitCode = 1
        }
    } else {
        Write-Host "[WARN] Korean model directory not found: $koreanDir"
        $exitCode = 1
    }

    Write-Output "=== WORLD MODEL ASSETS ==="
    $Results | Format-Table -AutoSize | Out-String -Width 220 | Write-Output
    Write-Output "=== WORLD MODEL ASSETS JSON ==="
    $Results | ConvertTo-Json -Depth 4 -Compress | Write-Output
} finally {
    if (Test-Path -LiteralPath $TempDir) {
        Remove-Item -LiteralPath $TempDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}

$invalid = @($Results | Where-Object { -not $_.valid })
$leftover = @(Get-ChildItem -LiteralPath $ModelsDir -Recurse -Filter "*.tar.bz2" -File -ErrorAction SilentlyContinue)
if ($leftover.Count -gt 0) {
    Write-Output "[WARN] Leftover archives found: $($leftover.Count)"
    $exitCode = 1
}
if ($invalid.Count -gt 0) {
    Write-Output "[FAIL] Invalid assets: $($invalid.asset -join ', ')"
    $exitCode = 1
}
Write-Output "TOTAL_ASSETS=$($Results.Count) VALID=$(($Results | Where-Object { $_.valid }).Count) LEFTOVER_ARCHIVES=$($leftover.Count)"
if ($exitCode -eq 0) {
    Write-Output "SETUP_WORLD_MODELS_PASS"
}
exit $exitCode
