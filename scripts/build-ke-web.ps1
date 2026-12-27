param(
    [string]$MotherRoot = (Join-Path (Split-Path -Parent $PSScriptRoot) '.ke'),
    [string]$PublishDirectory = '',
    [string]$ScratchRoot = '',
    [switch]$Offline,
    [switch]$Plan,
    [switch]$VerifyInputs
)

$ErrorActionPreference = 'Stop'
$sdkVersion = '10.0.403'
$sdkUrl = 'https://builds.dotnet.microsoft.com/dotnet/Sdk/10.0.403/dotnet-sdk-10.0.403-win-x64.zip'
$sdkSha512 = '7a114c318fa7f1d9822991b534b2814d0e78386ceda816b371f5141acefe741d87ccb606ede06cadac8f9ac5070e32b708a67bbd1619ff5e5a7858a27874ef48'
$repositoryRoot = Split-Path -Parent $PSScriptRoot
$projectRoot = Join-Path $repositoryRoot 'src\KeWeb'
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
$packageRoot = Join-Path $stagingPath 'nuget\packages'
$runtimeVersion = '10.0.14'
$runtimePackages = 'microsoft.netcore.app.runtime.win-x64', 'microsoft.aspnetcore.app.runtime.win-x64'
$runtimePins = @{
    'microsoft.netcore.app.runtime.win-x64' = 'a3ea61b4a2da6d28e562dd1cdacf80eb4dd6b9727b0a2b47f9d6aba90dbbcb1f'
    'microsoft.aspnetcore.app.runtime.win-x64' = '91638ac8382c437e71c0739a0e3123290f9bf48bcd01e616352a86add5571089'
}
if ($Plan -and $VerifyInputs) { throw 'Choose -Plan or -VerifyInputs.' }
$catalog = Get-Content -LiteralPath (Join-Path $repositoryRoot 'catalog\modules.json') -Raw -Encoding utf8 | ConvertFrom-Json
$inputs = @($catalog.modules.'ke-web'.inputs)
$sdkLock = @($inputs | Where-Object { $_.id -ceq "dotnet-sdk-$sdkVersion-win-x64" })
if ($inputs.Count -ne 3 -or $sdkLock.Count -ne 1 -or $sdkLock[0].kind -cne 'download' -or
    $sdkLock[0].url -cne $sdkUrl -or $sdkLock[0].sha512 -cne $sdkSha512 -or $sdkLock[0].bytes -ne $sdkBytes -or
    $sdkLock[0].seed -cne "staging/toolchain/dotnet-sdk-$sdkVersion-win-x64.zip") {
    throw 'The SDK input differs from the pinned ke-web catalog.'
}
$runtimeLocks = foreach ($package in $runtimePackages) {
    $filename = "$package.$runtimeVersion.nupkg"
    $url = "https://api.nuget.org/v3-flatcontainer/$package/$runtimeVersion/$filename"
    $lock = @($inputs | Where-Object { $_.id -ceq "$package-$runtimeVersion" })
    if ($lock.Count -ne 1 -or $lock[0].kind -cne 'download' -or $lock[0].url -cne $url -or
        $lock[0].seed -cne "staging/nuget/packages/$filename" -or $lock[0].sha256 -cne $runtimePins[$package] -or
        $lock[0].bytes -le 0) {
        throw "The NuGet input differs from the pinned ke-web catalog: $package"
    }
    [ordered]@{
        package = $package
        version = $runtimeVersion
        file = $filename
        url = $url
        bytes = [long]$lock[0].bytes
        sha256 = $runtimePins[$package]
    }
}

function Assert-KeWebFile([string]$Path, [long]$Length, [string]$Algorithm, [string]$Digest) {
    $item = Get-Item -Force -LiteralPath $Path
    if ($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
        $item.Length -ne $Length -or (Get-FileHash -LiteralPath $Path -Algorithm $Algorithm).Hash -ine $Digest) {
        throw "$Algorithm or size mismatch. Preserved at $Path"
    }
}

function Confirm-KeWebRuntimePackages([switch]$Download, [switch]$Restored) {
    foreach ($record in $runtimeLocks) {
        $seed = Join-Path $packageRoot $record.file
        $cache = Join-Path $packageRoot "$($record.package)\$runtimeVersion\$($record.file)"
        if ($Restored) {
            $cache = Join-Path $env:NUGET_PACKAGES "$($record.package)\$runtimeVersion\$($record.file)"
            Assert-KeWebFile $cache $record.bytes 'SHA256' $record.sha256
            continue
        }
        $hasCache = Test-Path -LiteralPath $cache
        if ($hasCache) { Assert-KeWebFile $cache $record.bytes 'SHA256' $record.sha256 }
        if (Test-Path -LiteralPath $seed) {
            Assert-KeWebFile $seed $record.bytes 'SHA256' $record.sha256
        } elseif (-not $hasCache) {
            if (-not $Download) { throw "Missing pinned NuGet package at $seed" }
            $pending = $seed + '.part'
            $curlOptions = @('--disable', '--fail', '--location', '--proto', '=https', '--proto-redir', '=https',
                '--retry', '2', '--connect-timeout', '20', '--max-filesize', $record.bytes,
                '--continue-at', '-', '--output', $pending, $record.url)
            & curl.exe @curlOptions
            if ($LASTEXITCODE -ne 0) { throw "NuGet download incomplete. curl exit $LASTEXITCODE. Preserved $pending" }
            Assert-KeWebFile $pending $record.bytes 'SHA256' $record.sha256
            Move-Item -LiteralPath $pending -Destination $seed
        }
    }
}

function Get-KeWebSourcePaths([string]$Directory) {
    foreach ($child in Get-ChildItem -Force -LiteralPath $Directory) {
        if ($child.Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw "Linked source paths are not permitted: $($child.FullName)"
        }
        if ($child.PSIsContainer) {
            if ($child.Name -notin 'obj', 'bin' -and -not $child.Name.StartsWith('.')) {
                Get-KeWebSourcePaths $child.FullName
            }
        } elseif ($child.Extension -ieq '.cs') {
            $child.FullName
        }
    }
}

function Get-KeWebSourceInventory {
    $files = @(
        Join-Path $PSScriptRoot 'build-ke-web.ps1'
        Join-Path $PSScriptRoot 'dev-env.ps1'
        Join-Path $projectRoot 'global.json'
        Join-Path $projectRoot 'KeWeb.csproj'
        Join-Path $repositoryRoot 'config\tier-a-rules.json'
        foreach ($item in $project.SelectNodes('/Project/ItemGroup/ReviewedText')) {
            foreach ($name in $item.Include.Split(';')) {
                [IO.Path]::GetFullPath((Join-Path $projectRoot $name))
            }
        }
        Get-KeWebSourcePaths $projectRoot
    )
    foreach ($path in $files | Sort-Object) {
        $source = Get-Item -Force -LiteralPath $path
        if ($source.PSIsContainer -or ($source.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw "An ordinary source file is required: $path"
        }
        [ordered]@{
            path = $source.FullName.Substring($repositoryRoot.Length + 1).Replace('\', '/')
            bytes = $source.Length
            sha256 = (Get-FileHash -LiteralPath $source.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
        }
    }
}

$globalJson = Get-Content -Raw -LiteralPath (Join-Path $projectRoot 'global.json') | ConvertFrom-Json
[xml]$project = Get-Content -Raw -LiteralPath (Join-Path $projectRoot 'KeWeb.csproj')
$sourceFiles = @(Get-KeWebSourceInventory)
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
        source_files = $sourceFiles
        runtime_packages = @($runtimeLocks)
        staging = $workStagingPath
        nuget_packages = Join-Path $stagingPath 'nuget\packages'
        publish = $PublishDirectory
        offline = [bool]$Offline
    } | ConvertTo-Json -Depth 5
    return
}
if (($Offline -or $VerifyInputs) -and -not $hasArchive) {
    throw "Offline build requires a verified SDK archive at $archive"
}
if ($VerifyInputs) {
    Assert-KeWebFile $archive $sdkBytes 'SHA512' $sdkSha512
    Confirm-KeWebRuntimePackages
    [ordered]@{
        inputs_verified = $true
        sdk_sha512 = $sdkSha512
        runtime_packages = @($runtimeLocks)
        source_files = $sourceFiles
    } | ConvertTo-Json -Depth 5
    return
}
$isolated = $Offline -and $ScratchRoot
$buildDirectories = @($buildPath, $PublishDirectory)
if (-not $isolated) { $buildDirectories += $toolchainPath }
$cacheRoot = Join-Path $workStagingPath 'nuget\packages'
foreach ($directory in $buildDirectories) { New-Item -ItemType Directory -Path $directory -Force | Out-Null }

& (Join-Path $PSScriptRoot 'dev-env.ps1') -ScratchRoot $workStagingPath -SdkRoot $sdkRoot -NuGetPackages $cacheRoot
$env:DOTNET_CLI_WORKLOAD_UPDATE_NOTIFY_DISABLE = 'true'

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
Assert-KeWebFile $archive $sdkBytes 'SHA512' $sdkSha512
Confirm-KeWebRuntimePackages -Download:(-not $Offline)
# With a separate scratch root the offline toolchain is an immutable input.
$receiptRoot = if ($Offline -and $ScratchRoot) { $buildPath } else { $toolchainPath }
$sdkReceipt = Join-Path $receiptRoot "dotnet-sdk-$sdkVersion.json"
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
    if ($isolated) { throw "Read-only SDK must already be installed at $sdkRoot" }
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

# Give MSBuild a verified snapshot without machine-local package settings.
$inputRoot = Join-Path $buildPath ('inputs-' + [guid]::NewGuid().ToString('N'))
$feed = Join-Path $inputRoot 'feed'
New-Item -ItemType Directory -Path $feed | Out-Null
try {
    foreach ($row in $sourceFiles) {
        $dest = Join-Path $inputRoot $row.path
        New-Item -ItemType Directory -Path (Split-Path -Parent $dest) -Force | Out-Null
        Copy-Item -LiteralPath (Join-Path $repositoryRoot $row.path) -Destination $dest
        Assert-KeWebFile $dest $row.bytes 'SHA256' $row.sha256
    }
    foreach ($record in $runtimeLocks) {
        $seed = Join-Path $packageRoot $record.file
        if (-not (Test-Path -LiteralPath $seed)) {
            $seed = Join-Path $packageRoot "$($record.package)\$runtimeVersion\$($record.file)"
        }
        $dest = Join-Path $feed $record.file
        Copy-Item -LiteralPath $seed -Destination $dest
        Assert-KeWebFile $dest $record.bytes 'SHA256' $record.sha256
    }
    $restoreConfig = Join-Path $inputRoot 'offline.config'
    Set-Content -LiteralPath $restoreConfig -Encoding ascii -Value '<configuration><packageSources><clear/></packageSources></configuration>'
    $restoreOptions = @('--source', $feed, '-p:NuGetAudit=false', "-p:RestoreConfigFile=$restoreConfig")
    Push-Location -LiteralPath (Join-Path $inputRoot 'src\KeWeb')
    try {
        $actualSdk = (& $dotnet --version).Trim()
        if ($LASTEXITCODE -ne 0 -or $actualSdk -ne $sdkVersion) { throw "Expected SDK $sdkVersion. Found $actualSdk" }
        $objectPath = (Join-Path $inputRoot 'obj') + '\'
        $binaryPath = (Join-Path $inputRoot 'bin') + '\'
        & $dotnet publish '.\KeWeb.csproj' -c Release -r win-x64 --self-contained true `
            --disable-build-servers --nologo -v minimal -o $PublishDirectory `
            "-p:BaseIntermediateOutputPath=$objectPath" "-p:MSBuildProjectExtensionsPath=$objectPath" `
            "-p:BaseOutputPath=$binaryPath" @restoreOptions
        if ($LASTEXITCODE -ne 0) { throw "ke-web publish failed with exit $LASTEXITCODE" }
    }
    finally { Pop-Location }
}
finally {
    $resolved = [IO.Path]::GetFullPath($inputRoot)
    if ([IO.Path]::GetDirectoryName($resolved) -ine [IO.Path]::GetFullPath($buildPath) -or
        [IO.Path]::GetFileName($resolved) -cnotmatch '^inputs-[a-f0-9]{32}$') {
        throw 'Unexpected scratch directory'
    }
    Remove-Item -LiteralPath $resolved -Recurse -Force
}

$licenseDirectory = Join-Path $PublishDirectory 'licenses'
New-Item -ItemType Directory -Path $licenseDirectory -Force | Out-Null
Confirm-KeWebRuntimePackages -Restored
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
    Where-Object { $_.Name -ne 'ke-publish-manifest.json' } | Sort-Object FullName | ForEach-Object {
        [ordered]@{
            path = $_.FullName.Substring($pubPrefix.Length).Replace('\', '/')
            bytes = $_.Length
            sha256 = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
        }
    }
$postBuildSources = @(Get-KeWebSourceInventory)
if ((ConvertTo-Json -Depth 5 -Compress -InputObject $sourceFiles) -cne
    (ConvertTo-Json -Depth 5 -Compress -InputObject $postBuildSources)) {
    throw 'Build inputs changed during publication. No new receipt has been issued.'
}
[ordered]@{
    sdk = $sdkVersion
    runtime = '10.0.14'
    target_framework = 'net10.0'
    runtime_identifier = 'win-x64'
    self_contained = $true
    source_files = $sourceFiles
    runtime_packages = @($runtimeLocks)
    files = @($publishFiles)
} | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $PublishDirectory 'ke-publish-manifest.json') -Encoding utf8
Write-Output "Published ke-web to $PublishDirectory"
