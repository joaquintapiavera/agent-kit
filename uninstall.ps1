[CmdletBinding()]
param([switch]$ArchiveRuntime,[Parameter(DontShow)][string]$IsolatedProfile)
. (Join-Path $PSScriptRoot 'manage.ps1') -IsolatedProfile $IsolatedProfile
if ($IsolatedProfile -and $ArchiveRuntime) { throw 'ArchiveRuntime is unavailable in a test profile.' }
if (-not (Test-Path -LiteralPath $Installed)) {
    Write-Host 'Agent Kit is already absent.'
    return
}
$descriptor = Join-Path $Installed 'runtime.local.json'
if (-not (Test-Path -LiteralPath $descriptor) -or
    (Get-Content -Raw -LiteralPath $descriptor | ConvertFrom-Json).managedBy -ne 'agent-kit-install-v1') {
    throw 'Refusing to remove a plugin not managed by install.ps1.'
}
$runtime = (Get-Content -Raw -LiteralPath $descriptor | ConvertFrom-Json).path
$archive = $null
if ($ArchiveRuntime) {
    $actual = (Resolve-Path -LiteralPath $runtime).Path
    $receiptPath = Join-Path $actual 'state\installation-receipt.json'
    if (-not (Test-Path -LiteralPath $receiptPath -PathType Leaf)) {
        throw 'The runtime has no verified installation receipt.'
    }
    $receipt = Get-Content -LiteralPath $receiptPath -Raw | ConvertFrom-Json
    if ($receipt.runtime -ine $actual -or $receipt.source -ine $Kit -or $receipt.installed -ine $Installed) {
        throw 'The runtime receipt does not match this installation.'
    }
    $archive = Join-Path (Split-Path $actual -Parent) ("agent-kit-runtime-archived-" + (Get-Date -Format yyyyMMdd-HHmmss-fff))
    if (Test-Path -LiteralPath $archive) { throw 'The runtime archive destination already exists.' }
}
$before = Get-LiveFingerprint
$backup = Save-GeminiBackup
Invoke-KitPlugin -Arguments @('uninstall','agent-kit')
if (Test-Path -LiteralPath $Installed) { throw 'The CLI did not remove the installed plugin.' }
if ((Get-LiveFingerprint) -ne $before) {
    throw 'The live MCP configuration or OAuth files changed during removal.'
}
Write-Host "Agent Kit removed. Verified pre-removal backup: $backup"
if ($archive) {
    Move-Item -LiteralPath $actual -Destination $archive
    Write-Host "Runtime archived: $archive"
} else {
    Write-Host 'Source, cached runtime and evidence remain available for reinstall.'
}
