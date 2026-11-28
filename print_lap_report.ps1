param([switch]$Extended, [switch]$Monochrome)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing
[Console]::InputEncoding = [Text.Encoding]::UTF8
$lines = [Console]::In.ReadToEnd() -split '\r?\n'
$document = New-Object System.Drawing.Printing.PrintDocument
$logo = $null
$ink = $null
try {
    $asset = Join-Path $PSScriptRoot 'assets\indoorraceway-logo.png'
    if (Test-Path -LiteralPath $asset) {
        $logo = [Drawing.Image]::FromFile($asset)
    }
    if (-not $document.PrinterSettings.IsValid) {
        throw 'No Windows default printer is available.'
    }
    if ($Monochrome) {
        $document.DefaultPageSettings.Color = $false
        $ink = [Drawing.Imaging.ImageAttributes]::new()
        $matrix = [Drawing.Imaging.ColorMatrix]::new()
        $matrix.Matrix00 = $matrix.Matrix01 = $matrix.Matrix02 = 0.299
        $matrix.Matrix10 = $matrix.Matrix11 = $matrix.Matrix12 = 0.587
        $matrix.Matrix20 = $matrix.Matrix21 = $matrix.Matrix22 = 0.114
        $ink.SetColorMatrix($matrix)
    } elseif ($document.PrinterSettings.SupportsColor) {
        $document.DefaultPageSettings.Color = $true
    }
    $document.DocumentName = if ($Extended) { 'Indoor Raceway Extended Lap Report' } else { 'Indoor Raceway Lap Time Summary' }
    $document.PrintController = New-Object System.Drawing.Printing.StandardPrintController
    $cursor = @{ Line = 0 }
    $document.add_PrintPage({
        param($sender, $page)
        $bounds = $page.MarginBounds
        $headerSpace = 0
        if ($logo -and $cursor.Line -eq 0) {
            $logoWidth = [single][Math]::Min([Math]::Min(240.0, $bounds.Width), $bounds.Height * 0.18 * $logo.Width / $logo.Height)
            $logoHeight = [single]($logoWidth * $logo.Height / $logo.Width)
            $left = $bounds.Left + ($bounds.Width - $logoWidth) / 2
            if ($ink) {
                $destination = [Drawing.Rectangle]::new([int]$left, $bounds.Top, [int]$logoWidth, [int]$logoHeight)
                $page.Graphics.DrawImage($logo, $destination, 0, 0, $logo.Width, $logo.Height, [Drawing.GraphicsUnit]::Pixel, $ink)
            } else {
                $page.Graphics.DrawImage($logo, [single]$left, [single]$bounds.Top, $logoWidth, $logoHeight)
            }
            $headerSpace = $logoHeight + 12
        }
        $textHeight = $bounds.Height - $headerSpace
        $font = [Drawing.Font]::new('Consolas', 10)
        try {
            $widest = 0
            foreach ($line in $lines) {
                $width = $page.Graphics.MeasureString($line, $font).Width
                $widest = [Math]::Max($widest, $width)
            }
            $scale = [Math]::Min(1.0, $bounds.Width / [Math]::Max(1.0, $widest))
            if (-not $Extended) {
                $height = $font.GetHeight($page.Graphics) * $lines.Count
                $scale = [Math]::Min($scale, $textHeight / [Math]::Max(1.0, $height))
            }
            if ($scale -lt 1) {
                $font.Dispose()
                $font = [Drawing.Font]::new('Consolas', [single](9.9 * $scale))
            }
            $spacing = $font.GetHeight($page.Graphics)
            $perPage = [Math]::Max(1, [Math]::Floor($textHeight / $spacing))
            if (-not $Extended) {
                $perPage = $lines.Count
            }
            for ($row = 0; $row -lt $perPage -and $cursor.Line -lt $lines.Count; $row++) {
                $y = [single]($bounds.Top + $headerSpace + $row * $spacing)
                $page.Graphics.DrawString($lines[$cursor.Line], $font, [Drawing.Brushes]::Black,
                    [single]$bounds.Left, $y)
                $cursor.Line++
            }
            $page.HasMorePages = $cursor.Line -lt $lines.Count
        } finally {
            $font.Dispose()
        }
    })
    $document.Print()
} finally {
    $document.Dispose()
    if ($logo) { $logo.Dispose() }
    if ($ink) { $ink.Dispose() }
}
