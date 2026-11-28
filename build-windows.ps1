param([string]$Python = 'python', [string]$DistDirectory, [switch]$Helper)

$ErrorActionPreference = 'Stop'
$build = Join-Path $PSScriptRoot $(if ($Helper) { 'build\windows-helper' } else { 'build\windows' })
$dist = if ($DistDirectory) { $DistDirectory } else { Join-Path $PSScriptRoot 'dist' }
New-Item -ItemType Directory -Force -Path $build, $dist | Out-Null

$arguments = @(
    '-m', 'PyInstaller', '--noconfirm', '--onefile', '--windowed',
    '--name', $(if ($Helper) { 'Indoor Raceway Helper' } else { 'Indoor Raceway Timing' }), '--distpath', $dist,
    '--workpath', $build, '--specpath', $build
)
$timingResources = @(
    'assets', 'decoder_bridge.ps1', 'decoder_bridge.cs', 'send_timer_frame.ps1',
    'print_lap_report.ps1', 'customer_signup.html',
    'android\build\customer\Indoor-Raceway-Customer.apk'
)
foreach ($resource in $(if (!$Helper) { $timingResources })) {
    $path = Join-Path $PSScriptRoot $resource
    if (-not (Test-Path -LiteralPath $path)) { throw "Build resource missing: $resource" }
    $target = Split-Path -Parent $resource
    if ($resource -eq 'assets') { $target = 'assets' }
    if (-not $target) { $target = '.' }
    $arguments += @('--add-data', "$path;$target")
}
$arguments += (Join-Path $PSScriptRoot $(if ($Helper) { 'windows_helper.py' } else { 'timing_porirua.py' }))
& $Python @arguments
if ($LASTEXITCODE -ne 0) { throw "Windows build exited with code $LASTEXITCODE" }
Write-Output (Join-Path $dist $(if ($Helper) { 'Indoor Raceway Helper.exe' } else { 'Indoor Raceway Timing.exe' }))
