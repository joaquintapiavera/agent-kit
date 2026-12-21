param([string]$IsolatedProfile)
$ErrorActionPreference = 'Stop'
$ActualProfile = [Environment]::GetFolderPath('UserProfile')
$ProfileRoot = $ActualProfile
$Kit = $PSScriptRoot
if ($IsolatedProfile) {
    $ProfileRoot = (Resolve-Path -LiteralPath $IsolatedProfile).Path
    $sandboxParent = (Split-Path $Kit -Parent) + '\'
    if (-not $ProfileRoot.StartsWith($sandboxParent,[StringComparison]::OrdinalIgnoreCase) -or
        -not (Test-Path -LiteralPath (Join-Path $ProfileRoot '.gemini') -PathType Container)) {
        throw 'The isolated test profile must be a prepared sibling of the source kit.'
    }
}
$Gemini = Join-Path $ProfileRoot '.gemini'
$Installed = Join-Path $Gemini 'config\plugins\agent-kit'
$LiveMcp = Join-Path $Gemini 'config\mcp_config.json'
$BackupRoot = Join-Path $ProfileRoot '.gemini-backups'
$Agy = (Get-Command agy.exe -ErrorAction SilentlyContinue | Select-Object -First 1).Source
if (-not $Agy) { $Agy = Join-Path $ActualProfile '.gemini\bin\agy.exe' }

function Write-KitJson($Path, $Value) {
    $encoding = New-Object System.Text.UTF8Encoding($false)
    [IO.File]::WriteAllText($Path, ($Value | ConvertTo-Json -Depth 20), $encoding)
}

function Save-GeminiBackup([string]$Preverified) {
    if ($Preverified) {
        $backup = (Resolve-Path -LiteralPath $Preverified).Path
        $official = (Resolve-Path -LiteralPath $BackupRoot).Path
        if ((Split-Path $backup -Parent) -ine $official) { throw 'Expect a timestamped backup under .gemini-backups.' }
    } else {
        $backup = Join-Path $BackupRoot (Get-Date -Format 'yyyyMMdd-HHmmss-fff')
        if (Test-Path -LiteralPath $backup) { throw 'Backup destination already exists.' }
    }
    if (@(Get-ChildItem -LiteralPath $Gemini -Recurse -Force -Attributes ReparsePoint).Count) {
        throw 'Backup stopped because .gemini contains reparse points.'
    }
    Write-Host "Verifying backup at $backup"
    for ($i = 0; $i -lt 5; $i++) {
        if (-not $Preverified -or $i -gt 0) {
            & robocopy.exe $Gemini $backup /E /COPY:DAT /DCOPY:DAT /R:1 /W:1 /NFL /NDL /NP /NJH /NJS | Out-Null
            if ($LASTEXITCODE -ge 8) { throw "Backup copy failed with code $LASTEXITCODE." }
        }
        & robocopy.exe $Gemini $backup /L /E /COPY:DAT /DCOPY:DAT /R:0 /W:0 /NFL /NDL /NP /NJH /NJS | Out-Null
        if ($LASTEXITCODE -eq 0) { return $backup }
    }
    throw 'Backup verification failed. No installation or removal was attempted.'
}

function Get-LiveFingerprint {
    $paths = @($LiveMcp)
    foreach ($folder in 'antigravity','antigravity-cli','antigravity-ide') {
        $paths += Join-Path $Gemini "$folder\mcp_oauth_tokens.json"
    }
    return (($paths | ForEach-Object {
        if (Test-Path -LiteralPath $_ -PathType Leaf) { (Get-FileHash -LiteralPath $_).Hash }
        else { 'absent' }
    }) -join '|')
}

function Invoke-KitPlugin {
    param([string[]]$Arguments)
    $previous = @{}
    $variables = @{USERPROFILE=$ProfileRoot}
    if ($IsolatedProfile) {
        $variables.LOCALAPPDATA = Join-Path $ProfileRoot 'Local'
        $variables.APPDATA = Join-Path $ProfileRoot 'Roaming'
    }
    try {
        foreach($key in $variables.Keys) {
            $previous[$key] = [Environment]::GetEnvironmentVariable($key,'Process')
            [Environment]::SetEnvironmentVariable($key,$variables[$key],'Process')
        }
        & $Agy plugin @Arguments
        if ($LASTEXITCODE) { throw "Antigravity plugin operation failed with code $LASTEXITCODE." }
    } finally {
        foreach($key in $previous.Keys) {
            [Environment]::SetEnvironmentVariable($key,$previous[$key],'Process')
        }
    }
}
