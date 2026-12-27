<#
.SYNOPSIS
Build the Windows launcher offline with Windows' .NET Framework 4.x C# compiler.
.EXAMPLE
.\scripts\build-launcher.ps1 -Test -OutputDirectory .\out
.DESCRIPTION
The default output is package\Start-KE.exe. The -Test switch runs mock launcher
and service checks first; no model, network download or original disk is needed.
Use an x64 Windows desktop session. The legacy compiler stamps executable files,
so matching source and options do not imply byte-for-byte identical binaries.
#>
[CmdletBinding()]
param(
    [string] $OutputDirectory,
    [switch] $Test
)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
if (-not $OutputDirectory) { $OutputDirectory = Join-Path $projectRoot 'package' }
$OutputDirectory = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutputDirectory)
if (-not $env:WINDIR) { throw 'The launcher requires Windows and .NET Framework 4.x.' }
$compiler = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path -LiteralPath $compiler -PathType Leaf)) {
    throw "Missing .NET Framework C# compiler at $compiler"
}
$sources = @(
    (Join-Path $projectRoot 'src\WindowsLauncher.cs')
    (Join-Path $projectRoot 'src\ToolServices.cs')
)
$flags = @(
    '/nologo', '/codepage:65001', '/utf8output', '/optimize+', '/platform:x64',
    '/reference:System.Web.Extensions.dll', '/reference:System.Drawing.dll',
    '/reference:System.Windows.Forms.dll',
    "/resource:$(Join-Path $projectRoot 'assets.json'),KnowledgeEmber.Assets"
)

if ($Test) {
    $testOutput = Join-Path ([IO.Path]::GetTempPath()) ('KE-tests-' + [Guid]::NewGuid().ToString('N'))
    [IO.Directory]::CreateDirectory($testOutput) | Out-Null
    foreach ($name in 'LauncherTests', 'ToolServicesTests', 'TranscriptSaveTests') {
        $exe = Join-Path $testOutput "$name.exe"
        $testSource = Join-Path $projectRoot "tests\$name.cs"
        & $compiler @flags '/target:exe' "/main:KnowledgeEmber.$name" "/out:$exe" @sources $testSource
        if ($LASTEXITCODE -ne 0) { throw "Cannot compile $name" }
        & $exe
        if ($LASTEXITCODE -ne 0) { throw "$name failed" }
    }
}

[IO.Directory]::CreateDirectory($OutputDirectory) | Out-Null
$target = Join-Path $OutputDirectory 'Start-KE.exe'
& $compiler @flags '/target:winexe' '/main:KnowledgeEmber.Program' "/out:$target" @sources
if ($LASTEXITCODE -ne 0) { throw 'Cannot compile Start-KE.exe' }
Write-Output "Built $target"
