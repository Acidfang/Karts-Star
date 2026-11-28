param(
    [string]$DataDirectory = $PSScriptRoot,
    [string]$Source,
    [switch]$StageOnly,
    [switch]$Install
)

$ErrorActionPreference = 'Stop'
if ($Install -and $StageOnly) { throw 'Choose either staging or installation.' }
$DataDirectory = (Resolve-Path -LiteralPath $DataDirectory).Path
$config = Join-Path $DataDirectory 'update-source.txt'
if (!$Source) {
    $Source = if (Test-Path -LiteralPath $config) {
        (Get-Content -LiteralPath $config -Raw).Trim()
    } else {
        Join-Path $DataDirectory 'updates\release'
    }
}
$remote = $Source -match '^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/releases/latest/download/?$'
if (!$remote -and (!$Source -or $Source -match '://' -or ![IO.Path]::IsPathRooted($Source))) {
    throw 'Use an absolute release folder or a GitHub HTTPS releases/latest/download URL.'
}

function Copy-ReleaseAsset([string]$Name, [string]$Destination) {
    if ($remote) {
        Invoke-WebRequest -UseBasicParsing -Uri ($Source.TrimEnd('/') + '/' + $Name) -OutFile $Destination -TimeoutSec 90
    } else {
        Copy-Item -LiteralPath (Join-Path $Source $Name) -Destination $Destination
    }
}

function Install-Release($Apps, [string]$BuildDirectory) {
    $desktop = [Environment]::GetFolderPath('DesktopDirectory')
    $shell = New-Object -ComObject WScript.Shell
    $root = $DataDirectory.TrimEnd('\') + '\'
    $programs = @(
        foreach ($name in $Apps.Keys) {
            $shortcut = $shell.CreateShortcut((Join-Path $desktop "$name.lnk"))
            $program = $shortcut.TargetPath
            if (!$program) { $program = Join-Path $DataDirectory "app\$name.exe" }
            $program = [IO.Path]::GetFullPath($program)
            if (!$program.StartsWith($root, [StringComparison]::OrdinalIgnoreCase) -or
                ([IO.Path]::GetFileName($program) -notin @("$name.exe", $Apps[$name]))) {
                throw "The existing $name shortcut points outside the timing installation."
            }
            $id = [guid]::NewGuid().ToString('N')
            [pscustomobject]@{
                Shortcut = $shortcut
                Destination = $program
                Source = Join-Path $BuildDirectory $Apps[$name]
                Pending = "$program.$id.new"
                Backup = "$program.$id.bak"
                Swapped = $false
            }
        }
    )
    $running = Get-Process | Where-Object { $_.Path -in $programs.Destination }
    if ($running) {
        throw 'The update is staged. Close the timing desktop, standby and helper before installing.'
    }
    try {
        foreach ($app in $programs) {
            New-Item -ItemType Directory -Path (Split-Path -Parent $app.Destination) -Force | Out-Null
            Copy-Item -LiteralPath $app.Source -Destination $app.Pending
        }
        foreach ($app in $programs) {
            if (Test-Path -LiteralPath $app.Destination) {
                [IO.File]::Replace($app.Pending, $app.Destination, $app.Backup)
            } else {
                [IO.File]::Move($app.Pending, $app.Destination)
            }
            $app.Swapped = $true
        }
        foreach ($app in $programs) {
            $app.Shortcut.TargetPath = $app.Destination
            $app.Shortcut.WorkingDirectory = $DataDirectory
            $app.Shortcut.Arguments = '--data-dir "' + $DataDirectory + '"'
            $app.Shortcut.IconLocation = "$($app.Destination),0"
            $app.Shortcut.Save()
        }
    } catch {
        foreach ($app in $programs) {
            if ($app.Swapped) {
                if (Test-Path -LiteralPath $app.Backup) {
                    Move-Item -LiteralPath $app.Backup -Destination $app.Destination -Force
                } else {
                    Remove-Item -LiteralPath $app.Destination
                }
            }
        }
        throw
    } finally {
        foreach ($app in $programs) {
            if (Test-Path -LiteralPath $app.Pending) { Remove-Item -LiteralPath $app.Pending }
        }
    }
    foreach ($app in $programs) {
        if (Test-Path -LiteralPath $app.Backup) { Remove-Item -LiteralPath $app.Backup }
    }
}

$library = Join-Path $DataDirectory 'updates\installed'
New-Item -ItemType Directory -Path $library -Force | Out-Null
$pending = Join-Path $library ([guid]::NewGuid().ToString())
New-Item -ItemType Directory -Path $pending | Out-Null
try {
    $manifestPath = Join-Path $pending 'release.json'
    Copy-ReleaseAsset 'release.json' $manifestPath
    $release = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json
    if ($release.version -notmatch '^[0-9]+\.[0-9]+\.[0-9]+$') { throw 'Invalid release version.' }
    $installed = Join-Path $DataDirectory 'installed-release.txt'
    if ((Test-Path -LiteralPath $installed) -and
        ([version]$release.version -le [version](Get-Content -LiteralPath $installed -Raw).Trim())) {
        Write-Output 'The installed version is up to date.'
        return
    }
    $apps = [ordered]@{
        'Indoor Raceway Timing' = 'Indoor-Raceway-Timing.exe'
        'Indoor Raceway Helper' = 'Indoor-Raceway-Helper.exe'
    }
    foreach ($name in $apps.Values) {
        $asset = Join-Path $pending $name
        Copy-ReleaseAsset $name $asset
        $expected = $release.sha256.$name
        if ($expected -notmatch '^[0-9a-f]{64}$' -or
            (Get-FileHash -LiteralPath $asset -Algorithm SHA256).Hash -ne $expected) {
            throw "Checksum mismatch for $name."
        }
    }
    $target = Join-Path $library $release.version
    if (!(Test-Path -LiteralPath $target)) {
        Move-Item -LiteralPath $pending -Destination $target
    }
    foreach ($name in $apps.Values) {
        if ((Get-FileHash -LiteralPath (Join-Path $target $name) -Algorithm SHA256).Hash -ne $release.sha256.$name) {
            throw 'The staged version differs from the release manifest.'
        }
    }
    if ($Install) {
        Install-Release $apps $target
        Set-Content -LiteralPath $installed -Value $release.version -Encoding Ascii
        Write-Output "Windows release $($release.version) was installed at the existing program paths."
    } else {
        Write-Output "Windows release $($release.version) is staged. The running apps and shortcuts are unchanged."
    }
} finally {
    if (Test-Path -LiteralPath $pending) {
        Get-ChildItem -LiteralPath $pending -File | Remove-Item
        Remove-Item -LiteralPath $pending
    }
}
