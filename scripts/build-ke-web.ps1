param(
    [string]$MotherRoot = (Join-Path (Split-Path -Parent $PSScriptRoot) '.ke'),
    [string]$PublishDirectory = '',
    [string]$ScratchRoot = '',
    [switch]$Offline,
    [switch]$Plan
)

$ErrorActionPreference = 'Stop'
$sdkVersion = '10.0.403'
$sdkUrl = 'https://builds.dotnet.microsoft.com/dotnet/Sdk/10.0.403/dotnet-sdk-10.0.403-win-x64.zip'
$sdkSha512 = '7a114c318fa7f1d9822991b534b2814d0e78386ceda816b371f5141acefe741d87ccb606ede06cadac8f9ac5070e32b708a67bbd1619ff5e5a7858a27874ef48'
$projectRoot = Join-Path (Split-Path -Parent $PSScriptRoot) 'src\KeWeb'
$motherPath = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($MotherRoot)
$stagingPath = Join-Path $motherPath 'staging'
$workStagingPath = if ($ScratchRoot) { $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($ScratchRoot) } else { $stagingPath }
$sdkRoot = Join-Path $stagingPath 'dotnet'
$toolchainPath = Join-Path $stagingPath 'toolchain'
$buildPath = Join-Path $workStagingPath 'build\KeWeb'
if (-not $PublishDirectory) { $PublishDirectory = Join-Path $stagingPath 'publish\ke-web' }
$PublishDirectory = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($PublishDirectory)

$archive = Join-Path $toolchainPath "dotnet-sdk-$sdkVersion-win-x64.zip"
$sdkBytes = 300745255
$hasArchive = Test-Path -LiteralPath $archive -PathType Leaf
$globalJson = Get-Content -Raw -LiteralPath (Join-Path $projectRoot 'global.json') | ConvertFrom-Json
[xml]$project = Get-Content -Raw -LiteralPath (Join-Path $projectRoot 'KeWeb.csproj')
if ($globalJson.sdk.version -ne $sdkVersion -or $globalJson.sdk.rollForward -ne 'disable' -or
    $project.Project.PropertyGroup.RuntimeFrameworkVersion -ne '10.0.14' -or
    $project.Project.PropertyGroup.RuntimeIdentifier -ne 'win-x64') {
    throw "Pinned SDK or runtime version differs from the project. Review the toolchain and licensing inputs."
}
if ($Plan) {
    [ordered]@{
        sdk = $sdkVersion
        source = $sdkUrl
        bytes = $sdkBytes
        sha512 = $sdkSha512
        archive = $archive
        archive_present = $hasArchive
        staging = $workStagingPath
        nuget_packages = Join-Path $stagingPath 'nuget\packages'
        publish = $PublishDirectory
        offline = [bool]$Offline
    } | ConvertTo-Json
    return
}
if ($Offline -and -not $hasArchive) {
    throw "Offline build requires a verified SDK archive at $archive"
}
$buildDirectories = @($toolchainPath, $buildPath, $PublishDirectory)
foreach ($directory in $buildDirectories) { New-Item -ItemType Directory -Path $directory -Force | Out-Null }

& (Join-Path $PSScriptRoot 'dev-env.ps1') -ScratchRoot $workStagingPath -SdkRoot $sdkRoot -NuGetPackages (Join-Path $stagingPath 'nuget\packages')
$restoreOptions = @()
if ($Offline) {
    $env:DOTNET_CLI_WORKLOAD_UPDATE_NOTIFY_DISABLE = 'true'
    $restoreOptions = @('--source', $env:NUGET_PACKAGES, '-p:NuGetAudit=false')
}

if (-not $hasArchive) {
    $partial = $archive + '.part'
    & curl.exe --disable --fail --location --proto '=https' --proto-redir '=https' --retry 2 `
        --connect-timeout 20 --max-filesize $sdkBytes --continue-at - --output $partial $sdkUrl
    if ($LASTEXITCODE -ne 0) { throw "SDK download incomplete. curl exit $LASTEXITCODE. Partial retained at $partial" }
    if ((Get-FileHash -LiteralPath $partial -Algorithm SHA512).Hash.ToLowerInvariant() -ne $sdkSha512) {
        throw "SDK SHA-512 mismatch. Partial retained at $partial"
    }
    Move-Item -LiteralPath $partial -Destination $archive
}
if ((Get-FileHash -LiteralPath $archive -Algorithm SHA512).Hash.ToLowerInvariant() -ne $sdkSha512) {
    throw "Existing SDK archive failed SHA-512. Preserved at $archive"
}
$sdkReceipt = Join-Path $toolchainPath "dotnet-sdk-$sdkVersion.json"
[ordered]@{
    version = $sdkVersion
    source = $sdkUrl
    metadata_source = 'https://builds.dotnet.microsoft.com/dotnet/release-metadata/10.0/releases.json'
    sha512 = $sdkSha512
    sha256 = (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash.ToLowerInvariant()
    bytes = (Get-Item -LiteralPath $archive).Length
} | ConvertTo-Json | Set-Content -LiteralPath $sdkReceipt -Encoding utf8

$dotnet = Join-Path $sdkRoot 'dotnet.exe'
if (-not (Test-Path -LiteralPath $dotnet)) {
    if (Test-Path -LiteralPath $sdkRoot) { throw "SDK destination already exists. Review $sdkRoot before installing." }
    $installing = Join-Path $stagingPath ('dotnet.installing-' + [guid]::NewGuid().ToString('N'))
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [IO.Compression.ZipFile]::ExtractToDirectory($archive, $installing)
    $resolvedInstalling = [IO.Path]::GetFullPath($installing)
    $resolvedSdkRoot = [IO.Path]::GetFullPath($sdkRoot)
    $stagingPrefix = [IO.Path]::GetFullPath($stagingPath).TrimEnd('\') + '\'
    if (-not $resolvedInstalling.StartsWith($stagingPrefix, [StringComparison]::OrdinalIgnoreCase) -or
        -not $resolvedSdkRoot.StartsWith($stagingPrefix, [StringComparison]::OrdinalIgnoreCase)) {
        throw 'SDK move target escaped its staging directory.'
    }
    Move-Item -LiteralPath $resolvedInstalling -Destination $resolvedSdkRoot
}

Push-Location -LiteralPath $projectRoot
try {
    $actualSdk = (& $dotnet --version).Trim()
    if ($LASTEXITCODE -ne 0 -or $actualSdk -ne $sdkVersion) { throw "Expected SDK $sdkVersion. Found $actualSdk" }
    $objectPath = (Join-Path $buildPath 'obj') + '\'
    $binaryPath = (Join-Path $buildPath 'bin') + '\'
    & $dotnet publish '.\KeWeb.csproj' -c Release -r win-x64 --self-contained true `
        --disable-build-servers --nologo -v minimal -o $PublishDirectory `
        "-p:BaseIntermediateOutputPath=$objectPath" "-p:MSBuildProjectExtensionsPath=$objectPath" `
        "-p:BaseOutputPath=$binaryPath" "-p:RestoreConfigFile=$(Join-Path $projectRoot 'NuGet.Config')" @restoreOptions
    if ($LASTEXITCODE -ne 0) { throw "ke-web publish failed with exit $LASTEXITCODE" }
}
finally { Pop-Location }

$licenseDirectory = Join-Path $PublishDirectory 'licenses'
New-Item -ItemType Directory -Path $licenseDirectory -Force | Out-Null
$runtimePackages = 'microsoft.netcore.app.runtime.win-x64', 'microsoft.aspnetcore.app.runtime.win-x64'
$licenseSources = foreach ($package in $runtimePackages) {
    $packageDirectory = Join-Path $env:NUGET_PACKAGES "$package\10.0.14"
    foreach ($name in @('LICENSE.TXT', 'THIRD-PARTY-NOTICES.TXT')) {
        $sourceFile = Join-Path $packageDirectory $name
        if (-not (Test-Path -LiteralPath $sourceFile)) { throw "Runtime notice missing at $sourceFile" }
        $fileName = "$package-$name"
        Copy-Item -LiteralPath $sourceFile -Destination (Join-Path $licenseDirectory $fileName) -Force
        [ordered]@{
            file = $fileName
            package = $package
            version = '10.0.14'
            source = "https://api.nuget.org/v3-flatcontainer/$package/10.0.14/$package.10.0.14.nupkg"
            bytes = (Get-Item -LiteralPath $sourceFile).Length
            sha256 = (Get-FileHash -LiteralPath $sourceFile -Algorithm SHA256).Hash.ToLowerInvariant()
        }
    }
}
@($licenseSources) | ConvertTo-Json -Depth 4 |
    Set-Content -LiteralPath (Join-Path $licenseDirectory 'SOURCES.json') -Encoding utf8

$pubPrefix = $PublishDirectory.TrimEnd('\', '/') + '\'
$publishFiles = Get-ChildItem -LiteralPath $PublishDirectory -File -Recurse |
    Where-Object { $_.Name -ne 'ke-publish-manifest.json' } | ForEach-Object {
        [ordered]@{
            path = $_.FullName.Substring($pubPrefix.Length).Replace('\', '/')
            bytes = $_.Length
            sha256 = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
        }
    }
[ordered]@{
    sdk = $sdkVersion
    runtime = '10.0.14'
    target_framework = 'net10.0'
    runtime_identifier = 'win-x64'
    self_contained = $true
    files = @($publishFiles)
} | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $PublishDirectory 'ke-publish-manifest.json') -Encoding utf8
Write-Output "Published ke-web to $PublishDirectory"
