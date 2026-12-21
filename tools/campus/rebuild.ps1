# Run in PowerShell from the project root. Each run gets its own staging directory.
[CmdletBinding()]
param(
    [string] $Blender = 'F:/blender.exe',
    [string] $Honghe = 'tmp/recheck/round3/three/hh',
    [string] $Xinghu = 'tmp/recheck/round3/two/xh',
    [string] $Modules = 'frontend/node_modules',
    [switch] $Publish
)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../..')).Path
$survey = 'design/campus-five/honghe/survey'
$public = 'frontend/public/assets/campus'
$index = 'frontend/src/campus/places.json'
$common = @('--background', '--factory-startup', '--disable-autoexec', '--python-exit-code', '1')
Push-Location -LiteralPath $root
try {
    $stage = 'tmp/campus-export26/' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff')
    New-Item -ItemType Directory -Path $stage | Out-Null
    Write-Output "Staging $stage"
    & $Blender @common -P "$survey/check.py" -- $Honghe $Xinghu 'tmp/zhijin/ready'
    if ($LASTEXITCODE) { throw 'Source validation failed' }
    & $Blender @common -P 'tools/campus/previews.py' -- $stage
    if ($LASTEXITCODE) { throw 'Preview render failed' }
    & $Blender @common -P 'tools/campus/export.py' -- $stage $Honghe $Xinghu
    if ($LASTEXITCODE) { throw 'Export failed' }
    & node 'tools/campus/check.mjs' $stage $Modules
    if ($LASTEXITCODE) { throw 'Staged assets failed verification' }
    if ($Publish) {
        $before = "$stage/before"
        New-Item -ItemType Directory -Path $before | Out-Null
        if (Test-Path -LiteralPath $public) { Copy-Item -LiteralPath $public -Destination "$before/campus" -Recurse }
        if (Test-Path -LiteralPath $index) { Copy-Item -LiteralPath $index -Destination $before }
        New-Item -ItemType Directory -Path $public, (Split-Path -Parent $index) -Force | Out-Null
        Copy-Item -Path "$stage/*.glb.gz", "$stage/*.webp", "$stage/manifest.json" -Destination $public
        Copy-Item -LiteralPath "$stage/places.json" -Destination $index
        & node 'tools/campus/check.mjs' $public $Modules $index
        if ($LASTEXITCODE) { throw "Published assets failed verification. See $before" }
        Write-Output "Verified $public. Previous assets saved in $before"
    }
} finally {
    Pop-Location
}
