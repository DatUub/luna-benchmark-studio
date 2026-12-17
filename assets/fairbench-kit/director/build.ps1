param([string]$Out = (Join-Path (Split-Path -Parent $PSScriptRoot) 'tools\fairbench_director.dll'))
$ErrorActionPreference = 'Stop'
$vcvars = $null
$vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
if (Test-Path $vswhere) {
    $install = & $vswhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
    if ($install) { $cand = Join-Path $install.Trim() 'VC\Auxiliary\Build\vcvars64.bat'; if (Test-Path $cand) { $vcvars = $cand } }
}
$src = Join-Path $PSScriptRoot 'src\lib.rs'
New-Item -ItemType Directory -Force -Path (Split-Path -Parent $Out) | Out-Null
$cmd = "`"$src`""
if ($vcvars) {
    & cmd /c "`"$vcvars`" >nul && rustc --edition 2021 --crate-type cdylib -O -C panic=abort `"$src`" -o `"$Out`""
} else {
    & rustc --edition 2021 --crate-type cdylib -O -C panic=abort $src -o $Out
}
if ($LASTEXITCODE -ne 0) { throw "rustc failed with exit $LASTEXITCODE" }
Write-Host "Built $Out ($((Get-Item $Out).Length) bytes)"
