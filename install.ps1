[CmdletBinding()]
param(
    [string]$Uv,
    [string]$Python313,
    [string]$Python314,
    [string]$RuntimePath,
    [string]$BackupPath
)
. (Join-Path $PSScriptRoot 'manage.ps1')
function Get-ExecutableFingerprint($Descriptor) {
    # A source README edit is not a reason to replace a live Windows plugin.
    return (([string]$Descriptor.fingerprint -split '\|' | Where-Object { $_ -notmatch '^README\.md=' }) -join '|')
}
if (-not $RuntimePath) { $RuntimePath = Join-Path (Split-Path $Kit -Parent) 'agent-kit-runtime' }
$RuntimePath = [IO.Path]::GetFullPath($RuntimePath)
if ($RuntimePath.StartsWith($Kit + '\', [StringComparison]::OrdinalIgnoreCase) -or $RuntimePath -ieq $Kit) {
    throw 'The runtime directory must be separate from the installable source.'
}
if (-not $Uv) { $Uv = $env:AGENT_KIT_UV }
if (-not $Uv) { $Uv = (Get-Command uv.exe -ErrorAction SilentlyContinue | Select-Object -First 1).Source }
if (-not $Uv) {
    $localUv = Join-Path (Split-Path $Kit -Parent) 'uv-bin\uv.exe'
    if (Test-Path -LiteralPath $localUv -PathType Leaf) { $Uv = $localUv }
}
if (-not $Uv) { throw 'Find uv.exe and pass its path with -Uv.' }
New-Item -Path $RuntimePath -ItemType Directory -Force | Out-Null
$state = Join-Path $RuntimePath 'state'
New-Item -Path $state -ItemType Directory -Force | Out-Null
if (Test-Path -LiteralPath $Installed) {
    $oldDescriptor = Join-Path $Installed 'runtime.local.json'
    if (-not (Test-Path -LiteralPath $oldDescriptor)) { throw 'An unmanaged plugin already occupies agent-kit.' }
    if ((Get-Content -Raw -LiteralPath $oldDescriptor | ConvertFrom-Json).managedBy -ne 'agent-kit-install-v1') {
        throw 'An unmanaged plugin already occupies agent-kit.'
    }
}

$oldEnvironment = @{}
foreach ($name in 'UV_PROJECT_ENVIRONMENT','UV_CACHE_DIR','UV_PYTHON_INSTALL_DIR','UV_LINK_MODE','TEMP','TMP') {
    $oldEnvironment[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
}
try {
    $env:UV_CACHE_DIR = Join-Path $RuntimePath 'cache'
    $env:UV_PYTHON_INSTALL_DIR = Join-Path $RuntimePath 'interpreters'
    $env:UV_LINK_MODE = 'copy'
    $env:TEMP = $state
    $env:TMP = $state
    foreach ($target in @(
        @{Project=$Kit; Environment='python'; Python=$Python313},
        @{Project=(Join-Path $Kit 'runtime\windows-mcp'); Environment='windows-mcp'; Python=$Python314}
    )) {
        $env:UV_PROJECT_ENVIRONMENT = Join-Path $RuntimePath $target.Environment
        $options = @('sync','--locked','--project',$target.Project)
        if ($target.Python) { $options += @('--python',$target.Python) }
        & $Uv @options
        if ($LASTEXITCODE) { throw "Runtime setup failed for $($target.Environment)." }
    }
} finally {
    foreach ($name in $oldEnvironment.Keys) {
        [Environment]::SetEnvironmentVariable($name, $oldEnvironment[$name], 'Process')
    }
}

$bundle = Join-Path $RuntimePath ('bundle-' + [guid]::NewGuid().ToString('N'))
New-Item -Path $bundle -ItemType Directory | Out-Null
foreach ($file in 'plugin.json','mcp_config.json','allowed-apps.json','README.md','hooks.json') {
    Copy-Item -LiteralPath (Join-Path $Kit $file) -Destination $bundle
}
foreach ($folder in 'rules','skills','scripts','assets') {
    $source = Join-Path $Kit $folder
    foreach ($item in (Get-ChildItem -LiteralPath $source -File -Recurse | Where-Object Extension -in '.py','.md','.png')) {
        $relative = $item.FullName.Substring($Kit.Length + 1)
        $destination = Join-Path $bundle $relative
        New-Item -Path (Split-Path $destination -Parent) -ItemType Directory -Force | Out-Null
        Copy-Item -LiteralPath $item.FullName -Destination $destination
    }
}
$runtimePython = Join-Path $RuntimePath 'python\Scripts\python.exe'
$mcp = Join-Path $bundle 'mcp_config.json'
$mcpObject = Get-Content -Raw -LiteralPath $mcp | ConvertFrom-Json
$mcpObject.mcpServers.'agent-kit-desktop'.command = $runtimePython
Write-KitJson $mcp $mcpObject
$files = @(Get-ChildItem -LiteralPath $bundle -File -Recurse | Sort-Object FullName |
    ForEach-Object { $_.FullName.Substring($bundle.Length + 1) + '=' + (Get-FileHash -LiteralPath $_.FullName).Hash })
Write-KitJson (Join-Path $bundle 'runtime.local.json') @{
    path=$RuntimePath; managedBy='agent-kit-install-v1'; fingerprint=($files -join '|')
}
$before = Get-LiveFingerprint
$backup = Save-GeminiBackup $BackupPath
Invoke-KitPlugin -Arguments @('validate',$bundle,'--strict')
$current = if (Test-Path -LiteralPath (Join-Path $Installed 'runtime.local.json')) {
    Get-Content -Raw -LiteralPath (Join-Path $Installed 'runtime.local.json') | ConvertFrom-Json
}
$next = Get-Content -Raw -LiteralPath (Join-Path $bundle 'runtime.local.json') | ConvertFrom-Json
if (-not $current -or (Get-ExecutableFingerprint $current) -ne (Get-ExecutableFingerprint $next) -or $current.path -ne $next.path) {
    try { Invoke-KitPlugin -Arguments @('install',$bundle) }
    catch {
        Write-Host 'If Windows reports a file lock, close Agent Kit conversations before retrying the native replacement.'
        throw
    }
} else {
    Write-Host 'Installed executable assets already match the source and runtime.'
}
if (-not (Test-Path -LiteralPath (Join-Path $Installed 'runtime.local.json'))) {
    throw 'The native CLI did not install the expected plugin assets.'
}
$actual = Get-Content -Raw -LiteralPath (Join-Path $Installed 'runtime.local.json') | ConvertFrom-Json
if ((Get-ExecutableFingerprint $actual) -ne (Get-ExecutableFingerprint $next) -or $actual.path -ne $next.path) {
    throw 'The installed plugin fingerprint does not match the verified staged bundle.'
}
$listed = (Invoke-KitPlugin -Arguments @('list','--json') | Out-String) | ConvertFrom-Json
$matches = @($listed | Where-Object name -eq 'agent-kit')
if ($matches.Count -ne 1) { throw 'The Agent Kit plugin was not uniquely discoverable.' }
if (-not $matches[0].enabled) { Invoke-KitPlugin -Arguments @('enable','agent-kit') }
$unchanged = (Get-LiveFingerprint) -eq $before
$receipt = @{installed=$Installed; source=$Kit; runtime=$RuntimePath; backup=$backup;
             nativeVersion=$matches[0].version; figmaAndGlobalMcpUnchanged=$unchanged}
Write-KitJson (Join-Path $state 'installation-receipt.json') $receipt
$receipt | ConvertTo-Json
if (-not $unchanged) { throw 'The live MCP configuration or OAuth files changed during installation; inspect before continuing.' }
