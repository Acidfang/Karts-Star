param(
    [string]$DecoderAddress = '192.168.3.91',
    [ValidateRange(1, 65535)][int]$Port = 23,
    [string]$QueuePath = (Join-Path $env:LOCALAPPDATA 'IndoorRaceway\DecoderQueue'),
    [switch]$SelfTest,
    [switch]$Standby
)

$ErrorActionPreference = 'Stop'
if (-not $SelfTest -and (Get-Process -Name Decoder17service -ErrorAction SilentlyContinue)) {
    throw 'Close Pixel Decoder Service before starting the Indoor Raceway decoder bridge.'
}
$vendorFolder = 'C:\Program Files (x86)\Pixelcom\Pixel Decoder Service'
$vendorDll = Join-Path $vendorFolder 'Decoder17.dll'
if (-not (Test-Path -LiteralPath $vendorDll)) {
    throw "Pixelcom decoder library was not found at $vendorDll"
}
$env:Path = "$vendorFolder;$env:Path"
[void][Reflection.Assembly]::LoadFrom($vendorDll)
Add-Type -Path (Join-Path $PSScriptRoot 'decoder_bridge.cs') -ReferencedAssemblies @(
    $vendorDll, 'System.dll', 'System.Drawing.dll', 'System.Windows.Forms.dll'
)
if ($SelfTest) {
    $testQueue = $null
    if ($PSBoundParameters.ContainsKey('QueuePath')) { $testQueue = $QueuePath }
    [IndoorRacewayDecoder]::SelfTest($testQueue)
} else {
    [IndoorRacewayDecoder]::Run($DecoderAddress, $Port, $QueuePath, $Standby.IsPresent)
}
