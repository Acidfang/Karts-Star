param(
    [string]$Sdk = $env:ANDROID_SDK_ROOT,
    [string]$Jdk = $env:JAVA_HOME,
    [switch]$Customer
)

$ErrorActionPreference = 'Stop'
if (-not $Sdk) { $Sdk = 'C:\Program Files (x86)\Android\android-sdk' }
if (-not $Jdk) { $Jdk = 'C:\Program Files (x86)\Android\openjdk\jdk-17.0.14' }
$env:JAVA_HOME = $Jdk
$tools = Join-Path $Sdk 'build-tools\35.0.0'
$platform = Join-Path $Sdk 'platforms\android-35\android.jar'
$buildRoot = Join-Path $PSScriptRoot 'build'
$build = if ($Customer) { Join-Path $buildRoot 'customer' } else { $buildRoot }
$classes = Join-Path $build 'classes'
$dex = Join-Path $build 'dex'
New-Item -ItemType Directory -Force -Path $build, $classes, $dex | Out-Null

function Invoke-BuildTool {
    param([string]$Program, [string[]]$Arguments)
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Program exited with $LASTEXITCODE" }
}

$zxing = Join-Path $buildRoot 'zxing-core.jar'
if (-not (Test-Path -LiteralPath $zxing)) {
    Invoke-BuildTool 'curl.exe' @('--fail', '--location', '--max-time', '60', '-o', $zxing,
        'https://repo.maven.apache.org/maven2/com/google/zxing/core/3.5.3/core-3.5.3.jar')
}
if ((Get-FileHash -LiteralPath $zxing).Hash -ne '8D8064C1636FDAEF7189DD9055C7D59950A8940A12F2293956446EC3C109FD82') {
    throw 'ZXing dependency checksum mismatch'
}

$utf8Sources = if ($Customer) {
    (Join-Path $PSScriptRoot 'src\ScanActivity.java')
    Get-ChildItem -LiteralPath (Join-Path $PSScriptRoot 'customer') -Filter '*.java' | ForEach-Object FullName
} else {
    Get-ChildItem -LiteralPath (Join-Path $PSScriptRoot 'src') -Filter '*.java' | ForEach-Object FullName
}
Invoke-BuildTool (Join-Path $Jdk 'bin\javac.exe') (@('-encoding', 'UTF-8', '--release', '8',
    '-classpath', "$platform;$zxing", '-d', $classes) + $utf8Sources)
$appJar = Join-Path $build 'app.jar'
Invoke-BuildTool (Join-Path $Jdk 'bin\jar.exe') @('cf', $appJar, '-C', $classes, '.')
Invoke-BuildTool (Join-Path $tools 'd8.bat') @('--lib', $platform, '--min-api', '24', '--output', $dex, $appJar, $zxing)

$unsigned = Join-Path $build 'unsigned.apk'
$aligned = Join-Path $build 'aligned.apk'
$apk = Join-Path $build $(if ($Customer) { 'Indoor-Raceway-Customer.apk' } else { 'Indoor-Raceway.apk' })
$manifest = if ($Customer) { 'CustomerManifest.xml' } else { 'AndroidManifest.xml' }
Invoke-BuildTool (Join-Path $tools 'aapt2.exe') @('link', '-I', $platform, '--manifest',
    (Join-Path $PSScriptRoot $manifest), '-A',
    (Join-Path (Split-Path -Parent $PSScriptRoot) 'assets'), '-o', $unsigned)
Invoke-BuildTool (Join-Path $Jdk 'bin\jar.exe') @('uf', $unsigned, '-C', $dex, 'classes.dex')
Invoke-BuildTool (Join-Path $tools 'zipalign.exe') @('-f', '4', $unsigned, $aligned)

$key = $env:INDOOR_RACEWAY_ANDROID_KEYSTORE
if ($key) {
    if (-not (Test-Path -LiteralPath $key) -or -not $env:INDOOR_RACEWAY_ANDROID_KEY_ALIAS -or
        -not $env:INDOOR_RACEWAY_ANDROID_STORE_PASSWORD -or -not $env:INDOOR_RACEWAY_ANDROID_KEY_PASSWORD) {
        throw 'Set the Android keystore, alias, store password and key password environment variables.'
    }
    $signing = @('--ks', $key, '--ks-key-alias', $env:INDOOR_RACEWAY_ANDROID_KEY_ALIAS,
        '--ks-pass', 'env:INDOOR_RACEWAY_ANDROID_STORE_PASSWORD', '--key-pass', 'env:INDOOR_RACEWAY_ANDROID_KEY_PASSWORD')
} else {
    $key = Join-Path $buildRoot 'debug.keystore'
    $signing = @('--ks', $key, '--ks-pass', 'pass:android')
}
if (-not $env:INDOOR_RACEWAY_ANDROID_KEYSTORE -and -not (Test-Path -LiteralPath $key)) {
    Invoke-BuildTool (Join-Path $Jdk 'bin\keytool.exe') @('-genkeypair', '-keystore', $key,
        '-storepass', 'android', '-keypass', 'android', '-alias', 'androiddebugkey',
        '-keyalg', 'RSA', '-keysize', '2048', '-validity', '10000', '-dname', 'CN=Indoor Raceway Debug')
}
Invoke-BuildTool (Join-Path $tools 'apksigner.bat') (@('sign') + $signing + @('--out', $apk, $aligned))
Invoke-BuildTool (Join-Path $tools 'apksigner.bat') @('verify', '--verbose', $apk)
Write-Output $apk
