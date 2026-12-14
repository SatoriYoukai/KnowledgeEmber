<#
.SYNOPSIS
Compile the standalone read-only Windows KE verifier with the system C# compiler.
.EXAMPLE
.\scripts\build-ke-verify.ps1 -Test
.DESCRIPTION
No network, package restore or elevation. Only -Test needs Python on the build PC.
The executable stays outside package/ and the selected release.
#>
[CmdletBinding()]
param([switch] $Test)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
if (-not $env:WINDIR) { throw 'Windows with .NET Framework 4.x is required.' }
$compiler = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path -LiteralPath $compiler -PathType Leaf)) {
    throw "Missing .NET Framework C# compiler at $compiler"
}
$directory = $projectRoot
foreach ($part in '.ke', 'tools') {
    $directory = Join-Path $directory $part
    $item = [IO.Directory]::CreateDirectory($directory)
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw "Refusing linked output folder: $directory"
    }
}
$target = Join-Path $directory 'KE-Verify.exe'
if (Test-Path -LiteralPath $target) {
    $existing = Get-Item -LiteralPath $target -Force
    if ($existing.PSIsContainer -or $existing.LinkType -or ($existing.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "Refusing linked or invalid output file: $target"
    }
}
$sources = @(
    (Join-Path $projectRoot 'src\KeVerify\Inventory.cs')
    (Join-Path $projectRoot 'src\KeVerify\SafePath.cs')
    (Join-Path $projectRoot 'src\KeVerify\Program.cs')
)
$flags = @(
    '/nologo', '/codepage:65001', '/utf8output', '/optimize+', '/platform:anycpu',
    '/target:exe', '/main:KnowledgeEmber.Verify.Program', '/warnaserror+'
)
& $compiler @flags "/out:$target" @sources
if ($LASTEXITCODE -ne 0) { throw "Cannot compile $target" }
if ($Test) {
    & python -B (Join-Path $projectRoot 'tests\test_ke_verify.py') --exe $target -v
    if ($LASTEXITCODE -ne 0) { throw 'Synthetic KE verifier tests failed.' }
}
Write-Output "Built $target"
