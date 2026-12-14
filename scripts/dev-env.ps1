param(
    [string]$ScratchRoot = (Join-Path (Split-Path -Parent $PSScriptRoot) '.ke\staging'),
    [string]$SdkRoot = '',
    [string]$NuGetPackages = ''
)

$ErrorActionPreference = 'Stop'
$scratch = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($ScratchRoot)
if (-not $SdkRoot) { $SdkRoot = Join-Path $scratch 'dotnet' }
if (-not $NuGetPackages) { $NuGetPackages = Join-Path $scratch 'nuget\packages' }
$dirs = @(
    $scratch,
    (Join-Path $scratch 'tmp'),
    (Join-Path $scratch 'dotnet-home'),
    $NuGetPackages,
    (Join-Path $scratch 'nuget\http-cache'),
    (Join-Path $scratch 'nuget\plugins-cache'),
    (Join-Path $scratch 'nuget\scratch'),
    (Join-Path $scratch 'pycache'),
    (Join-Path $scratch 'npm-cache'),
    (Join-Path $scratch 'codex-home')
)
foreach ($d in $dirs) { New-Item -ItemType Directory -Path $d -Force | Out-Null }

$env:TEMP = Join-Path $scratch 'tmp'
$env:TMP = $env:TEMP
$env:TMPDIR = $env:TEMP
$env:DOTNET_ROOT = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($SdkRoot)
$env:DOTNET_ROOT_X64 = $env:DOTNET_ROOT
$env:DOTNET_MULTILEVEL_LOOKUP = '0'
$env:DOTNET_CLI_HOME = Join-Path $scratch 'dotnet-home'
$env:DOTNET_CLI_TELEMETRY_OPTOUT = '1'
$env:DOTNET_SKIP_FIRST_TIME_EXPERIENCE = '1'
$env:DOTNET_GENERATE_ASPNET_CERTIFICATE = 'false'
$env:DOTNET_NOLOGO = '1'
$env:DOTNET_CLI_DO_NOT_USE_MSBUILD_SERVER = '1'
$env:MSBUILDDISABLENODEREUSE = '1'
$env:NUGET_PACKAGES = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($NuGetPackages)
$env:NUGET_HTTP_CACHE_PATH = Join-Path $scratch 'nuget\http-cache'
$env:NUGET_PLUGINS_CACHE_PATH = Join-Path $scratch 'nuget\plugins-cache'
$env:NUGET_SCRATCH = Join-Path $scratch 'nuget\scratch'
$env:PYTHONPYCACHEPREFIX = Join-Path $scratch 'pycache'
$env:PYTHONUTF8 = '1'
$env:NPM_CONFIG_CACHE = Join-Path $scratch 'npm-cache'
$env:CODEX_HOME = Join-Path $scratch 'codex-home'
