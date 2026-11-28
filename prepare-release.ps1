param(
    [Parameter(Mandatory)][ValidatePattern('^[0-9]+\.[0-9]+\.[0-9]+$')][string]$Version,
    [string]$WindowsBuild,
    [string]$OutputDirectory,
    [switch]$UseExistingBuilds
)

$ErrorActionPreference = 'Stop'
if (!$WindowsBuild) { $WindowsBuild = Join-Path $PSScriptRoot 'dist\release-build' }
if (!$OutputDirectory) { $OutputDirectory = Join-Path $PSScriptRoot 'updates\release' }
if (!$UseExistingBuilds) {
    if (!$env:INDOOR_RACEWAY_ANDROID_KEYSTORE) {
        throw 'Set INDOOR_RACEWAY_ANDROID_KEYSTORE to the key used to sign existing installs.'
    }
    $android = Join-Path $PSScriptRoot 'android\build-apk.ps1'
    & $android
    & $android -Customer
    $windows = Join-Path $PSScriptRoot 'build-windows.ps1'
    & $windows -DistDirectory $WindowsBuild
    & $windows -DistDirectory $WindowsBuild -Helper
}

$assets = [ordered]@{
    'Indoor-Raceway-Timing.exe' = (Join-Path $WindowsBuild 'Indoor Raceway Timing.exe')
    'Indoor-Raceway-Helper.exe' = (Join-Path $WindowsBuild 'Indoor Raceway Helper.exe')
    'Indoor-Raceway.apk' = (Join-Path $PSScriptRoot 'android\build\Indoor-Raceway.apk')
    'Indoor-Raceway-Customer.apk' = (Join-Path $PSScriptRoot 'android\build\customer\Indoor-Raceway-Customer.apk')
}
New-Item -ItemType Directory -Force -Path $OutputDirectory | Out-Null
$hashes = [ordered]@{}
foreach ($name in $assets.Keys) {
    $source = $assets[$name]
    if (!(Test-Path -LiteralPath $source -PathType Leaf)) { throw "Build artifact missing: $source" }
    Copy-Item -LiteralPath $source -Destination (Join-Path $OutputDirectory $name)
    $hashes[$name] = (Get-FileHash -LiteralPath $source -Algorithm SHA256).Hash.ToLowerInvariant()
}
$manifest = Join-Path $OutputDirectory 'release.json'
$temporary = "$manifest.new"
@{version=$Version; sha256=$hashes} | ConvertTo-Json | Set-Content -LiteralPath $temporary -Encoding UTF8
Move-Item -LiteralPath $temporary -Destination $manifest -Force
Write-Output $manifest
