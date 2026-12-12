param(
    [Parameter(Mandatory=$true)]
    [ValidateSet("Save", "Pause", "Rollback", "Status")]
    [string]$Action,

    [string]$TaskId = "",
    [string]$Message = "",
    [string]$Milestone = "",
    [string]$Tag = "",
    [switch]$NoPush
)

$ErrorActionPreference = "Stop"
$RepoRoot = "D:\BTL"
$StatePath = Join-Path $RepoRoot ".ai-ops\STATE.json"

function Resolve-GitExe {
    $cmd = Get-Command git -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $fallback = "C:\Program Files\Git\cmd\git.exe"
    if (Test-Path $fallback) { return $fallback }
    throw "Git executable not found in PATH or $fallback"
}

$GitExe = Resolve-GitExe

# Canonical Git base arguments. EVERY Git invocation MUST be splatted through
# this array so the Windows ownership mismatch on the repo root can never abort
# the script with "fatal: detected dubious ownership in repository".
$GitBaseArgs = @("-c", "safe.directory=D:/BTL", "-C", $RepoRoot)

function Invoke-Git {
    param([string[]]$GitArgs)
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $out = & $GitExe @GitBaseArgs @GitArgs 2>&1
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prev
    }
    if ($code -ne 0) {
        throw "Git command failed (exit $code): git $($GitArgs -join ' ')`n$out"
    }
    return $out
}

function Test-NoOversizedFiles {
    $maxBytes = 50MB
    $candidates = & $GitExe @GitBaseArgs status --porcelain
    foreach ($line in $candidates) {
        if ([string]::IsNullOrWhiteSpace($line)) { continue }
        $relPath = $line.Substring(3).Trim().Trim('"')
        $fullPath = Join-Path $RepoRoot $relPath
        if (Test-Path $fullPath -PathType Leaf) {
            $size = (Get-Item $fullPath).Length
            if ($size -gt $maxBytes) {
                $mb = [math]::Round($size / 1MB, 2)
                throw "BLOCKED: File '$relPath' is ${mb}MB (> 50MB GitHub safe limit). Add it to .gitignore before saving!"
            }
        }
    }
}

function Update-StateFile {
    param([string]$NewStatus, [string]$NewTag, [string]$CommitSha, [bool]$Synced)
    if (-not (Test-Path $StatePath)) { return }
    $state = Get-Content $StatePath -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($NewStatus) { $state.status = $NewStatus }
    if ($NewTag) { $state.last_savepoint_tag = $NewTag }
    if ($CommitSha) { $state.last_commit_sha = $CommitSha }
    $state.github_synced = $Synced
    $state.updated_at = (Get-Date).ToString("yyyy-MM-ddTHH:mm:ssK")
    $state | ConvertTo-Json -Depth 10 | Set-Content -Path $StatePath -Encoding UTF8
}

function Try-PushOrigin {
    if ($NoPush) { return $false }
    $remotes = Invoke-Git @("remote")
    if ($remotes -contains "origin") {
        $prev = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            & $GitExe @GitBaseArgs push origin main --tags 2>&1 | Out-Null
            $pushCode = $LASTEXITCODE
        } finally {
            $ErrorActionPreference = $prev
        }
        if ($pushCode -eq 0) {
            Write-Host "[GitHub] Synced main & tags to origin successfully."
            return $true
        } else {
            Write-Warning "[GitHub] Push failed (check network/auth). Local savepoint is intact."
            return $false
        }
    } else {
        Write-Host "[GitHub] Remote 'origin' not configured yet. Local savepoint created safely."
        return $false
    }
}

switch ($Action) {
    "Status" {
        $branch = (Invoke-Git @("branch", "--show-current")) -join ""
        $head = (Invoke-Git @("rev-parse", "--short", "HEAD")) -join ""
        $tags = & $GitExe @GitBaseArgs tag -l "savepoint/*" "milestone/*" "pause/*" --sort=-creatordate | Select-Object -First 10
        $remotes = & $GitExe @GitBaseArgs remote -v
        Write-Output "=== SAVE POINT STATUS (D:\BTL) ==="
        Write-Output "Branch : $branch"
        Write-Output "HEAD   : $head"
        Write-Output "Remotes: $(if ($remotes) { ($remotes -join '; ') } else { 'None (Local Only)' })"
        Write-Output "Recent Save Points:"
        if ($tags) { $tags | ForEach-Object { Write-Output "  - $_" } } else { Write-Output "  (none yet)" }
        Write-Output "Working Tree:"
        & $GitExe @GitBaseArgs status -s
    }

    "Save" {
        if (-not $TaskId) { throw "-TaskId is required for -Action Save (e.g. P0-T01)" }
        Test-NoOversizedFiles
        $tagName = "savepoint/$TaskId"
        $commitMsg = if ($Message) { "feat($TaskId): $Message" } else { "feat($TaskId): approved savepoint" }

        Update-StateFile -NewStatus "" -NewTag $tagName -CommitSha "" -Synced $false
        Invoke-Git @("add", "-A") | Out-Null
        $staged = Invoke-Git @("diff", "--cached", "--name-only")
        if ($staged) {
            Invoke-Git @("commit", "-m", $commitMsg) | Out-Null
        } else {
            Write-Host "[Save] No file changes to commit; tagging current HEAD."
        }

        $sha = ((Invoke-Git @("rev-parse", "--short", "HEAD")) -join "").Trim()
        Invoke-Git @("tag", "-f", "-a", $tagName, "-m", "Savepoint $TaskId - $commitMsg") | Out-Null
        if ($Milestone) {
            $msTag = "milestone/$Milestone"
            Invoke-Git @("tag", "-f", "-a", $msTag, "-m", "Milestone $Milestone at $TaskId") | Out-Null
            Write-Host "[Save] Created milestone tag: $msTag"
        }

        $synced = Try-PushOrigin
        Update-StateFile -NewStatus "" -NewTag $tagName -CommitSha $sha -Synced $synced
        Invoke-Git @("add", ".ai-ops/STATE.json") | Out-Null
        $stateChanged = Invoke-Git @("diff", "--cached", "--name-only")
        if ($stateChanged) {
            Invoke-Git @("commit", "-m", "chore($TaskId): record savepoint metadata $sha") | Out-Null
            $finalSha = ((Invoke-Git @("rev-parse", "--short", "HEAD")) -join "").Trim()
            Invoke-Git @("tag", "-f", "-a", $tagName, "-m", "Savepoint $TaskId - $commitMsg") | Out-Null
            if ($Milestone) {
                Invoke-Git @("tag", "-f", "-a", "milestone/$Milestone", "-m", "Milestone $Milestone at $TaskId") | Out-Null
            }
            if ($synced) { Try-PushOrigin | Out-Null }
            $sha = $finalSha
        }
        Write-Host "[Save] SUCCESS: Tag '$tagName' created at commit $sha (GitHub synced: $synced)."
    }

    "Pause" {
        Test-NoOversizedFiles
        $stamp = (Get-Date).ToString("yyyyMMdd-HHmm")
        $tagName = "pause/$stamp"
        $commitMsg = if ($Message) { "chore(pause): $Message" } else { "chore(pause): graceful pause savepoint $stamp" }

        Update-StateFile -NewStatus "PAUSED" -NewTag $tagName -CommitSha "" -Synced $false
        Invoke-Git @("add", "-A") | Out-Null
        $staged = & $GitExe @GitBaseArgs diff --cached --name-only
        if ($staged) {
            Invoke-Git @("commit", "-m", $commitMsg) | Out-Null
        }
        $sha = ((Invoke-Git @("rev-parse", "--short", "HEAD")) -join "").Trim()
        & $GitExe @GitBaseArgs tag -f -a $tagName -m "Graceful pause savepoint $stamp" | Out-Null
        $synced = Try-PushOrigin
        Write-Output "[Pause] SUCCESS: Safe pause tag '$tagName' created at $sha (GitHub synced: $synced). Safe to shut down."
    }

    "Rollback" {
        if (-not $Tag) { throw "-Tag is required for -Action Rollback (e.g. savepoint/P0-T00-bootstrap)" }
        $exists = & $GitExe @GitBaseArgs tag -l $Tag
        if (-not $exists) { throw "Tag '$Tag' does not exist!" }
        $stamp = (Get-Date).ToString("yyyyMMdd-HHmm")
        $backupBranch = "archive/before-rollback-$stamp"
        Invoke-Git @("branch", $backupBranch) | Out-Null
        Invoke-Git @("reset", "--hard", $Tag) | Out-Null
        $sha = ((Invoke-Git @("rev-parse", "--short", "HEAD")) -join "").Trim()
        Write-Output "[Rollback] SUCCESS: Restored main to '$Tag' ($sha). Previous state safely archived in branch '$backupBranch'."
    }
}
