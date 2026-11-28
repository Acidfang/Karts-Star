param(
    [string]$StartDate,
    [ValidateRange(1, 31)][int]$Days = 1,
    [switch]$Rolling,
    [switch]$AdoptExisting,
    [switch]$Preview,
    [Alias('Show')][switch]$KeepDate,
    [switch]$NextBooked,
    [string]$LogFile,
    [string]$Database = (Join-Path $PSScriptRoot 'timing_porirua_hits.sqlite3'),
    [string]$Python = 'python'
)

$ErrorActionPreference = 'Stop'
if ($LogFile) { $null = Start-Transcript -LiteralPath $LogFile -Force }
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type -Namespace IndoorRaceway -Name BrowserZOrder -MemberDefinition @'
[System.Runtime.InteropServices.StructLayout(System.Runtime.InteropServices.LayoutKind.Sequential)]
public struct Bounds { public int Left, Top, Right, Bottom; }
[System.Runtime.InteropServices.DllImport("user32.dll", SetLastError = true)]
public static extern bool SetWindowPos(System.IntPtr window, System.IntPtr order, int x, int y, int width, int height, uint flags);
[System.Runtime.InteropServices.DllImport("user32.dll")]
public static extern bool GetWindowRect(System.IntPtr window, out Bounds bounds);
[System.Runtime.InteropServices.DllImport("user32.dll")]
public static extern int GetSystemMetrics(int index);
[System.Runtime.InteropServices.DllImport("user32.dll")]
public static extern System.IntPtr GetForegroundWindow();
[System.Runtime.InteropServices.DllImport("user32.dll")]
public static extern bool SetForegroundWindow(System.IntPtr window);
'@
$A = [System.Windows.Automation.AutomationElement]
$S = [System.Windows.Automation.TreeScope]
$C = [System.Windows.Automation.ControlType]
$P = [System.Windows.Automation.PropertyCondition]
$Invoke = [System.Windows.Automation.InvokePattern]::Pattern
$enNZ = [Globalization.CultureInfo]::GetCultureInfo('en-NZ')
$today = [TimeZoneInfo]::ConvertTimeBySystemTimeZoneId([datetime]::UtcNow, 'New Zealand Standard Time').Date
$first = if ($StartDate) { [datetime]::ParseExact($StartDate, 'yyyy-MM-dd', $enNZ) } else { $today }
$importer = Join-Path $PSScriptRoot 'fareharbor_browser_import.py'
$OutputEncoding = [Text.UTF8Encoding]::new($false)
$env:PYTHONIOENCODING = 'utf-8'

function Find-ByName($container, $type, [string]$name) {
    if ($null -eq $container) { return }
    $criteria = [System.Windows.Automation.AndCondition]::new(
        [System.Windows.Automation.Condition[]]@($P::new($A::ControlTypeProperty, $type), $P::new($A::NameProperty, $name)))
    $container.FindFirst($S::Descendants, $criteria)
}

function Wait-Document($window) {
    $until = [DateTime]::UtcNow.AddSeconds(12)
    do {
        $doc = $window.FindFirst($S::Descendants, $P::new($A::ControlTypeProperty, $C::Document))
        if ($doc) { return $doc }
        Start-Sleep -Milliseconds 300
    } while ([DateTime]::UtcNow -lt $until)
    throw 'The signed-in Chrome window did not expose its page. Open the Manifest in that window and retry.'
}

function Use-Button($container, [string]$name) {
    $button = Find-ByName $container $C::Button $name
    if (!$button) { throw "FareHarbor control '$name' is unavailable." }
    Invoke-Background { $button.GetCurrentPattern($Invoke).Invoke() }
}

function Get-DashboardWindow {
    $processIds = @(Get-Process chrome -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Id)
    foreach ($candidate in $A::RootElement.FindAll($S::Children, [System.Windows.Automation.Condition]::TrueCondition)) {
        if ($candidate.Current.ProcessId -notin $processIds -or $candidate.Current.ClassName -ne 'Chrome_WidgetWin_1') { continue }
        $tabs = $candidate.FindAll($S::Descendants, $P::new($A::ControlTypeProperty, $C::TabItem))
        if ($tabs.Count -ne 1 -or $tabs.Item(0).Current.Name -notmatch 'Indoor Raceway|FareHarbor') { continue }
        $address = Find-ByName $candidate $C::Edit 'Address and search bar'
        if (!$address) { continue }
        $url = $address.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value
        if ($url -match '^(https://)?fareharbor\.com/indoorraceway/dashboard/(bookings|manifest)/') { $candidate }
    }
}

function Send-DashboardBehind($window) {
    # HWND_BOTTOM, keeping the same position, size, focus and owner order.
    if (![IndoorRaceway.BrowserZOrder]::SetWindowPos([IntPtr]$window.Current.NativeWindowHandle, [IntPtr]1, 0, 0, 0, 0, 0x213)) {
        throw 'Windows could not send the dedicated FareHarbor window behind the other windows.'
    }
}

function Move-Dashboard($window, [int]$x, [int]$y) {
    # HWND_BOTTOM, preserve dimensions and avoid activating Chrome.
    if (![IndoorRaceway.BrowserZOrder]::SetWindowPos([IntPtr]$window.Current.NativeWindowHandle, [IntPtr]1, $x, $y, 0, 0, 0x211)) {
        throw 'Windows could not move the dedicated FareHarbor window.'
    }
}

function Invoke-Background([scriptblock]$action) {
    $foreground = [IndoorRaceway.BrowserZOrder]::GetForegroundWindow()
    try {
        & $action
    } finally {
        if ($window -and $parkedX -ne $null) {
            $handle = [IntPtr]$window.Current.NativeWindowHandle
            Move-Dashboard $window $parkedX $original.Top
            if ($foreground -ne [IntPtr]::Zero -and $foreground -ne $handle) {
                # Chrome may activate after its accessibility call has already returned.
                $until = [DateTime]::UtcNow.AddMilliseconds(400)
                do {
                    if ([IndoorRaceway.BrowserZOrder]::GetForegroundWindow() -eq $handle) {
                        $null = [IndoorRaceway.BrowserZOrder]::SetForegroundWindow($foreground)
                        Move-Dashboard $window $parkedX $original.Top
                    }
                    Start-Sleep -Milliseconds 25
                } while ([DateTime]::UtcNow -lt $until)
            }
        }
    }
}

function Wait-Manifest($window, [datetime]$day) {
    $title = $day.ToString('dddd, MMMM d, yyyy', $enNZ) + ' | Indoor Raceway'
    $until = [DateTime]::UtcNow.AddSeconds(12)
    $reason = 'no Manifest document'
    do {
        try {
            $doc = $window.FindFirst($S::Descendants, $P::new($A::ControlTypeProperty, $C::Document))
            if ($doc) {
                $reason = 'expected date not yet shown'
                if ($doc.Current.Name -eq $title) {
                    $missing = @('Manifest: Default', 'Availabilities', 'All Items', 'Today', 'Next day' |
                        Where-Object { !(Find-ByName $doc $C::Button $_) })
                    if (!$missing.Count) { return $doc }
                    $reason = 'controls still missing: ' + ($missing -join ', ')
                }
            }
        } catch [System.Windows.Automation.ElementNotAvailableException] { }
        Start-Sleep -Milliseconds 220
    } while ([DateTime]::UtcNow -lt $until)
    throw "Could not verify the unfiltered FareHarbor Manifest for $($day.ToString('yyyy-MM-dd')) ($reason)."
}

function Read-Manifest($doc) {
    $clock = '\d{1,2}:\d{2}\s*[AP]M'
    $section = "^(.+?)\s+($clock(?:\s+[\u2013\u2014-]\s+$clock)?)`$"
    $types = [System.Windows.Automation.OrCondition]::new([System.Windows.Automation.Condition[]]@(
        $P::new($A::ControlTypeProperty, $C::Group), $P::new($A::ControlTypeProperty, $C::Button),
        $P::new($A::ControlTypeProperty, $C::Hyperlink)))
    $sections = [Collections.Generic.List[object]]::new()
    $current = $null
    $booking = $null
    $walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
    foreach ($element in $doc.FindAll($S::Descendants, $types)) {
        $kind = $element.Current.ControlType
        $name = $element.Current.Name.Trim()
        if ($kind -eq $C::Group -and $name -match $section) {
            $title, $time = $Matches[1].Trim(), $Matches[2].Trim()
            if (!(Find-ByName $element $C::Hyperlink $time)) { continue }
            $current = [pscustomobject]@{ title=$title; time=$time; count=$null; bookings=[Collections.Generic.List[object]]::new() }
            $sections.Add($current)
            $booking = $null
        } elseif ($kind -eq $C::Button -and $name -match '^(\d+) booked(?:\s+\d+ available)?$') {
            if (!$current -or $null -ne $current.count) { throw 'Unexpected availability count on the Manifest.' }
            $current.count = [int]$Matches[1]
        } elseif ($kind -eq $C::Hyperlink -and $name -match '^#(\d{5,20})$' -and $current) {
            $id = $Matches[1]
            $booking = [pscustomobject]@{ id=$id; contact=''; phone=''; email=''; drivers=''; tickets='' }
            $cell = $walker.GetParent($element)
            $row = if ($cell) { $walker.GetParent($cell) }
            if ($row -and $row.Current.ControlType -eq $C::DataItem) {
                foreach ($item in $row.FindAll($S::Children, $P::new($A::ControlTypeProperty, $C::DataItem))) {
                    $pattern = $null
                    if (!$item.TryGetCurrentPattern([System.Windows.Automation.TableItemPattern]::Pattern, [ref]$pattern)) { continue }
                    $header = @($pattern.Current.GetColumnHeaderItems() | ForEach-Object { $_.Current.Name.Trim() }) -join ' '
                    switch -Regex ($header) {
                        '^Contact( name)?$' {
                            $content = $item.Current.Name.Trim()
                            $contactLink = $item.FindFirst($S::Descendants, $P::new($A::ControlTypeProperty, $C::Hyperlink))
                            $booking.contact = if ($contactLink) { $contactLink.Current.Name.Trim() } else { $content }
                            if ($content -match '(?<!\w)\+?\d(?:[ ().-]*\d){6,15}(?!\w)') { $booking.phone = $Matches[0] }
                            if ($content -match '[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}') { $booking.email = $Matches[0] }
                        }
                        '^Phone( number)?$' { $booking.phone = $item.Current.Name.Trim() }
                        '^E-?mail( address)?$' { $booking.email = $item.Current.Name.Trim() }
                        '^(?:Customers|\d+ total)$' { $booking.tickets = $item.Current.Name.Trim() }
                    }
                }
            }
            $current.bookings.Add($booking)
        } elseif ($kind -eq $C::Button -and $booking -and $name -match '^(?:name and age|drivers?(?: names?)?):\s*(.*?)\s+Edit$') {
            $booking.drivers = $Matches[1]
        }
    }
    if (!$sections.Count) {
        if (!(Find-ByName $doc $C::Text 'No availabilities')) { throw 'The Manifest did not expose its availability list.' }
        return
    }
    if (@($sections | Where-Object { $null -eq $_.count }).Count) { throw 'The Manifest is still loading booked counts.' }
    foreach ($entry in $sections) {
        if ($entry.count -gt 0) { $entry }
    }
}

function Get-ManifestDate($window) {
    $address = Find-ByName $window $C::Edit 'Address and search bar'
    if (!$address) { return }
    $url = $address.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value
    if ($url -match '^(https://)?fareharbor\.com/indoorraceway/dashboard/manifest/date/(\d{4}-\d{2}-\d{2})/availabilities(?:/|$)') {
        return [datetime]::ParseExact($Matches[2], 'yyyy-MM-dd', $enNZ)
    }
}

function Move-ManifestDate($window, [datetime]$destination) {
    $failures = 0
    do {
        $shown = Get-ManifestDate $window
        if (!$shown) {
            Start-Sleep -Milliseconds 300
            $failures++
            continue
        }
        $doc = Wait-Manifest $window $shown
        if ($shown -eq $destination) { return $doc }
        if ((Get-ManifestDate $window) -ne $shown) { continue }
        $label = if ($shown -lt $destination) { 'Next day' } else { 'Previous day' }
        Use-Button $doc $label
        $until = [datetime]::UtcNow.AddSeconds(4)
        do {
            Start-Sleep -Milliseconds 250
            $after = Get-ManifestDate $window
        } while ((!$after -or $after -eq $shown) -and [datetime]::UtcNow -lt $until)
        if ($after -and [math]::Abs(($after - $destination).Days) -lt [math]::Abs(($shown - $destination).Days)) {
            $failures = 0
        } else {
            $failures++
        }
    } while ($failures -lt 4)
    throw "The Manifest date did not move to $($destination.ToString('yyyy-MM-dd'))."
}

$mutex = [Threading.Mutex]::new($false, 'Local\IndoorRacewayFareHarborBrowserSync')
$locked = $false
$window = $null
$parkedX = $null
$original = New-Object IndoorRaceway.BrowserZOrder+Bounds
$visited = $today
try {
    $locked = $mutex.WaitOne(0)
    if (!$locked) {
        if ($Rolling) { Write-Output 'Skipped this interval while another Manifest sync is running.'; return }
        throw 'A FareHarbor refresh is already running. Try again shortly.'
    }
    if ($Rolling) {
        $due = & $Python $importer $database $today.ToString('yyyy-MM-dd') --rolling-due
        if ($LASTEXITCODE) { throw 'Unable to read the FareHarbor refresh schedule.' }
        if ($due -eq 'yes') { $Days = 8 }
    }
    if ($NextBooked) { $Days = 31 }
    $windows = @(Get-DashboardWindow)
    if ($windows.Count -ne 1) { throw 'Leave one separate Chrome window with only the signed-in Indoor Raceway Manifest open.' }
    $window = $windows[0]
    if (![IndoorRaceway.BrowserZOrder]::GetWindowRect([IntPtr]$window.Current.NativeWindowHandle, [ref]$original)) {
        throw 'Windows could not read the dedicated FareHarbor window position.'
    }
    # Keep a sliver on the desktop so Chrome still exposes its accessibility tree.
    $parkedX = [IndoorRaceway.BrowserZOrder]::GetSystemMetrics(76) + [IndoorRaceway.BrowserZOrder]::GetSystemMetrics(78) - 2
    Move-Dashboard $window $parkedX $original.Top
    if (!(Get-ManifestDate $window)) {
        $doc = Wait-Document $window
        $manifest = Find-ByName $doc $C::Hyperlink ' Manifest'
        if (!$manifest) { $manifest = Find-ByName $doc $C::Hyperlink 'Manifest' }
        if (!$manifest) { throw 'The signed-in Manifest link is unavailable.' }
        Invoke-Background { $manifest.GetCurrentPattern($Invoke).Invoke() }
    }
    $doc = Move-ManifestDate $window $first
    $visited = $first
    Use-Button $window 'Reload'
    Start-Sleep -Milliseconds 1000
    $doc = Wait-Manifest $window $visited
    $found = $false
    for ($index = 0; $index -lt $Days; $index++) {
        $key = $visited.ToString('yyyy-MM-dd')
        $prior = $null
        $stableSince = [datetime]::UtcNow
        $deadline = $stableSince.AddSeconds(20)
        do {
            try {
                $doc = Wait-Manifest $window $visited
                $details = Find-ByName $doc $C::Button 'Show customer information'
                if ($details) {
                    $toggle = $details.GetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern)
                    if ($toggle.Current.ToggleState -eq [System.Windows.Automation.ToggleState]::Off) {
                        Invoke-Background { $toggle.Toggle() }
                        Start-Sleep -Milliseconds 650
                        $doc = Wait-Manifest $window $visited
                    }
                }
                $records = @(Read-Manifest $doc)
                $snapshot = ConvertTo-Json -InputObject $records -Depth 6 -Compress
                if ($snapshot -ne $prior) {
                    $stableSince = [datetime]::UtcNow
                    $prior = $snapshot
                }
                if (([datetime]::UtcNow - $stableSince).TotalSeconds -ge 3) { break }
            } catch {
                $prior = $null
            }
            if ([datetime]::UtcNow -ge $deadline) { throw "Could not verify the booked counts displayed on the Manifest for $key." }
            Start-Sleep -Milliseconds 500
        } while ($true)
        $options = @()
        if ($AdoptExisting -and $visited -eq $today) { $options += '--adopt' }
        if ($Preview) { $options += '--preview' }
        $report = $snapshot | & $Python $importer $database $key @options
        if ($LASTEXITCODE) { throw "Could not save the verified Manifest for $key." }
        Write-Output $report
        if ($NextBooked -and $report -match ': [1-9]\d* booked starts') {
            $found = $true
            break
        }
        if ($index + 1 -lt $Days) {
            $visited = $visited.AddDays(1)
            $doc = Move-ManifestDate $window $visited
        }
    }
    if ($NextBooked -and !$found) { throw "No booked dates found in the 31 days from $($first.ToString('yyyy-MM-dd'))." }
} finally {
    if ($window -and !$KeepDate -and $visited -ne $today) {
        try {
            $null = Move-ManifestDate $window $today
        } catch { }
    }
    if ($window) {
        try {
            if ($parkedX -ne $null) { Move-Dashboard $window $original.Left $original.Top }
            else { Send-DashboardBehind $window }
        }
        catch { Write-Warning $_.Exception.Message }
    }
    if ($locked) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
    if ($LogFile) { $null = Stop-Transcript }
}
