[CmdletBinding(DefaultParameterSetName='Single')]
param(
    [Parameter(Mandatory)][ValidatePattern('^COM[1-9][0-9]*$')][string]$Port,
    [Parameter(Mandatory, ParameterSetName='Single')][ValidatePattern('^67040467[0-9A-Fa-f]{10}16$')][string]$Frame,
    [Parameter(Mandatory, ParameterSetName='Countdown')][ValidateRange(1, 5999)][int]$CountdownSeconds,
    [Parameter(Mandatory, ParameterSetName='Stream')][switch]$Stream
)

$ErrorActionPreference = 'Stop'
function Convert-TimerFrame([string]$Encoded) {
    if ($Encoded -notmatch '^67040467[0-9A-Fa-f]{10}16$') {
        throw 'Invalid timer display frame.'
    }
    $decoded = [byte[]]::new(10)
    for ($i = 0; $i -lt $decoded.Length; $i++) {
        $decoded[$i] = [Convert]::ToByte($Encoded.Substring($i * 2, 2), 16)
    }
    if (($decoded[4] + $decoded[5] + $decoded[6] + $decoded[7]) % 256 -ne $decoded[8]) {
        throw 'Timer frame checksum mismatch.'
    }
    return ,$decoded
}
$single = $PSCmdlet.ParameterSetName -eq 'Single'
if ($single) { $bytes = Convert-TimerFrame $Frame }
$serial = [IO.Ports.SerialPort]::new($Port, 9600, [IO.Ports.Parity]::None, 8, [IO.Ports.StopBits]::One)
try {
    $serial.Handshake = [IO.Ports.Handshake]::None
    $serial.DtrEnable = $false
    $serial.RtsEnable = $false
    $serial.WriteTimeout = 500
    $serial.Open()
    if ($single) {
        $serial.Write($bytes, 0, $bytes.Length)
        $serial.BaseStream.Flush()
    } elseif ($Stream) {
        while ($null -ne ($encoded = [Console]::ReadLine())) {
            $bytes = Convert-TimerFrame $encoded
            $serial.Write($bytes, 0, $bytes.Length)
            $serial.BaseStream.Flush()
            [Console]::WriteLine("SENT $encoded")
            [Console]::Out.Flush()
        }
    } else {
        $clock = [Diagnostics.Stopwatch]::StartNew()
        $previous = -1
        do {
            $left = [Math]::Max(0, $CountdownSeconds - [int][Math]::Floor($clock.Elapsed.TotalSeconds))
            if ($left -ne $previous) {
                $parts = if ($left -ge 3600) {
                    @([int][Math]::Floor($left / 3600), [int][Math]::Floor(($left % 3600) / 60))
                } else {
                    @([int][Math]::Floor($left / 60), ($left % 60))
                }
                $digits = @([int][Math]::Floor($parts[0] / 10), ($parts[0] % 10),
                            [int][Math]::Floor($parts[1] / 10), ($parts[1] % 10))
                $checksum = ($digits[0] + $digits[1] + $digits[2] + $digits[3]) % 256
                $bytes = [byte[]](0x67, 4, 4, 0x67, $digits[0], $digits[1], $digits[2], $digits[3], $checksum, 0x16)
                $serial.Write($bytes, 0, $bytes.Length)
                $serial.BaseStream.Flush()
                $previous = $left
            }
            if ($left -gt 0) { Start-Sleep -Milliseconds 50 }
        } while ($left -gt 0)
    }
} finally {
    $serial.Dispose()
}
