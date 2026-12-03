#Requires -Version 5.1
<#
.SYNOPSIS
    Uninstalls user applications (Chrome, WPS Office, Telegram Desktop, ...)
    and keeps Windows system components.

.DESCRIPTION
    Reads the three Uninstall registry locations (HKLM 64-bit, HKLM 32-bit,
    HKCU), classifies every entry, and runs the vendor-registered uninstall
    command for entries classified as user applications.

    Default mode is a dry run: nothing is uninstalled. The plan is printed and
    written to a CSV report. Add -Execute to perform the uninstall, guarded by
    one typed YES confirmation.

    Built-in protection (entry is kept):
      - SystemComponent=1 entries
      - patches registered with ParentKeyName
      - ReleaseType Security Update / Update Rollup / Hotfix
      - Windows updates: "Update for ...", "Security Update ...", "Hotfix ...",
        KB*, "Update Assistant", "Microsoft Windows ..."
      - .NET / ASP.NET Core / Windows Desktop Runtime / VC++ and VB/C++
        redistributables / Visual Studio Tools for Office Runtime
      - ODBC and OLE DB drivers for SQL Server
      - Windows SDK, Windows Driver Package, Windows Feature/Subsystem, DirectX
      - Edge, WebView2
      - vendor driver packages: Intel, AMD, NVIDIA, Realtek, Broadcom, Qualcomm,
        Synaptics, ELAN, printer MP drivers, High Definition Audio

    The protection list errs on the side of keeping an entry: a missed app is
    a manual uninstall later, a removed driver or runtime is not.

    Scope: machine-wide entries and the current user's entries. Uninstall
    entries registered inside other users' profiles are not touched, and UWP
    / AppX packages are not touched.

.PARAMETER Execute
    Perform the uninstalls. Requires an elevated PowerShell session.

.PARAMETER Gui
    Open a WinForms window with a checkbox list of removable applications.
    The script relaunches itself elevated and STA automatically. Uses the
    built-in protection list; -Targets, -Exclude and -KeepMsi are ignored.

.PARAMETER Targets
    Optional regex list applied to DisplayName. When set, only matching
    entries are removed. Default: every entry that is not protected.

.PARAMETER Exclude
    Additional regexes to protect, on top of the built-in list.

.PARAMETER KeepMsi
    Also protect every product whose registry entry marks it as an MSI install
    (WindowsInstaller=1).

.PARAMETER Force
    Skip the typed YES confirmation when -Execute is used.

.PARAMETER TimeoutSeconds
    Per-uninstaller time limit, default 600 seconds. A timed-out process is
    stopped; child processes it spawned may survive.

.PARAMETER ReportPath
    CSV report path. Default: uninstall-report.csv next to this script.

.EXAMPLE
    .\Uninstall-UserApps.ps1
    Plan only, no changes.

.EXAMPLE
    .\Uninstall-UserApps.ps1 -Gui
    Open the window. The first launch asks for elevation.

.EXAMPLE
    .\Uninstall-UserApps.ps1 -Targets 'chrome','wps','telegram' -Execute
    Remove only entries whose names match one of these regexes.

.EXAMPLE
    .\Uninstall-UserApps.ps1 -Exclude 'CorpAgent.*' -Execute -Force
    Uninstall everything unprotected, keeping CorpAgent.
#>




# ---------- GUI mode ----------

# ---------- GUI mode (mặc định) ----------

if (-not $NoGui -and -not $Execute) {
    Add-Type -AssemblyName System.Windows.Forms
    Add-Type -AssemblyName System.Drawing

    $powershellPath = (Get-Process -Id $PID).Path
    $needsElevation = -not $isAdmin
    $needsSta = [System.Threading.Thread]::CurrentThread.GetApartmentState() -ne 'STA'

    if ($needsElevation -or $needsSta) {
        $relaunchArguments = @(
            '-NoProfile', '-ExecutionPolicy', 'Bypass', '-STA',
            '-File', ('"' + $PSCommandPath + '"'),
            '-ReportPath', ('"' + $ReportPath + '"')
        )
        try {
            if ($needsElevation) {
                $child = Start-Process -FilePath $powershellPath -Verb RunAs -ArgumentList $relaunchArguments -PassThru -ErrorAction Stop
            }
            else {
                $child = Start-Process -FilePath $powershellPath -ArgumentList $relaunchArguments -PassThru -ErrorAction Stop
            }
            $child.WaitForExit()
            exit 0
        }
        catch {
            [void][System.Windows.Forms.MessageBox]::Show(
                'Cần quyền Administrator.', 'Pro-KEVIN-KJC', 'OK', 'Error')
            exit 1
        }
    }

    $form = New-Object System.Windows.Forms.Form
    $form.Text = "Pro-KEVIN-KJC"
    $form.Icon = [System.Drawing.Icon]::ExtractAssociatedIcon($powershellPath)
    $form.StartPosition = "Manual"
    $form.Location = New-Object System.Drawing.Point(0, 0)
    $form.ControlBox = $true
    $form.MinimizeBox = $true
    $form.MaximizeBox = $false
    $form.FormBorderStyle = "FixedSingle"
    $form.ClientSize = New-Object System.Drawing.Size(100, 40)

    $form.Add_FormClosing({
        param($sender, $e)
        if ($e.CloseReason -eq "UserClosing") {
            $e.Cancel = $true
            $form.WindowState = "Minimized"
        }
    })

    $button = New-Object System.Windows.Forms.Button
    $button.Text = "XÓA"
    $button.Dock = "Fill"

    $button.Add_Click({
        $button.Enabled = $false
        try {
            $toRemove = New-Object System.Collections.Generic.List[object]
            foreach ($candidate in (Get-UninstallEntries)) {
                $reason = Get-SkipReason -Entry $candidate -Targets @() -Exclude @() -KeepMsi $false
                if (-not $reason) { $toRemove.Add($candidate) }
            }

            $results = New-Object System.Collections.Generic.List[object]
            $number = 0
            foreach ($entry in $toRemove) {
                $number++
                $button.Text = ('{0}/{1}' -f $number, $toRemove.Count)
                $form.Text = $entry.Name
                [System.Windows.Forms.Application]::DoEvents()

                $result = Invoke-UninstallEntry -Entry $entry -TimeoutMilliseconds $timeoutMilliseconds
                $results.Add([pscustomobject]@{
                    Name            = $entry.Name
                    Version         = $entry.Version
                    Publisher       = $entry.Publisher
                    Action          = 'REMOVE'
                    Reason          = ''
                    Method          = (Get-UninstallMethod $entry)
                    Status          = $result.Status
                    ExitCode        = $result.ExitCode
                    KeyStillPresent = $result.KeyStillPresent
                    Timestamp       = (Get-Date -Format 'yyyy-MM-dd HH:mm:ss')
                })
            }

            try { $results | Export-Csv -Path $ReportPath -NoTypeInformation -Encoding UTF8 } catch {}
        }
        finally {
            $form.Text = "Pro-KEVIN-KJC"
            $button.Text = "XÓA"
            $button.Enabled = $true
        }
    })

    $form.Controls.Add($button)
    [void]$form.ShowDialog()
    exit 0
}
# ---------- plan ----------

$entries = @(Get-UninstallEntries)

$plan = New-Object System.Collections.Generic.List[object]
foreach ($entry in $entries) {
    $reason = Get-SkipReason -Entry $entry -Targets $Targets -Exclude $Exclude -KeepMsi ([bool]$KeepMsi)
    $plan.Add([pscustomobject]@{
        Name      = $entry.Name
        Version   = $entry.Version
        Publisher = $entry.Publisher
        Action    = $(if ($reason) { 'KEEP' } else { 'REMOVE' })
        Reason    = $reason
        Method    = $(if ($reason) { '' } else { Get-UninstallMethod $entry })
        Entry     = $entry
    })
}

$planRemove = @($plan | Where-Object { $_.Action -eq 'REMOVE' })
$planKeep = @($plan | Where-Object { $_.Action -eq 'KEEP' })

if ($planRemove.Count -gt 0) {
    Write-Host 'WILL UNINSTALL:'
    $planRemove | Sort-Object Name |
        Format-Table -AutoSize -Property Name, Version, Method | Out-Host
}
else {
    Write-Host 'WILL UNINSTALL: nothing matched.'
}

Write-Host 'KEPT (grouped by reason):'
if ($planKeep.Count -gt 0) {
    $planKeep | Group-Object Reason | Sort-Object Count -Descending |
        ForEach-Object { [pscustomobject]@{ KeptCount = $_.Count; Reason = $_.Name } } |
        Format-Table -AutoSize | Out-Host
}

Write-Host ''
Write-Host ("Entries: {0}   To uninstall: {1}   Kept: {2}" -f $plan.Count, $planRemove.Count, $planKeep.Count)

$timestamp = Get-Date -Format 'yyyy-MM-dd HH:mm:ss'

$reportRows = foreach ($row in $plan) {
    [pscustomobject]@{
        Name            = $row.Name
        Version         = $row.Version
        Publisher       = $row.Publisher
        Action          = $row.Action
        Reason          = $row.Reason
        Method          = $row.Method
        Status          = 'planned'
        ExitCode        = ''
        KeyStillPresent = ''
        Timestamp       = $timestamp
    }
}

if (-not $Execute) {
    $reportRows | Export-Csv -Path $ReportPath -NoTypeInformation -Encoding UTF8
    Write-Host ''
    Write-Host "Dry run. Nothing was uninstalled. Plan written to: $ReportPath"
    Write-Host 'Review the WILL UNINSTALL list, then re-run with -Execute.'
    exit 0
}

# ---------- execute ----------

if (-not $Force) {
    $answer = Read-Host ("Type YES to uninstall {0} applications" -f $planRemove.Count)
    if ($answer -ne 'YES') {
        Write-Host 'Aborted. Nothing was uninstalled.'
        exit 0
    }
}

$results = New-Object System.Collections.Generic.List[object]
$index = 0

foreach ($row in $planRemove) {
    $index++
    $entry = $row.Entry
    Write-Host ("[{0}/{1}] {2}" -f $index, $planRemove.Count, $entry.Name)

    $uninstallResult = Invoke-UninstallEntry -Entry $entry -TimeoutMilliseconds $timeoutMilliseconds
    $status = $uninstallResult.Status
    $exitCode = $uninstallResult.ExitCode
    $stillPresent = $uninstallResult.KeyStillPresent

    if ($status -eq 'manual-required') {
        Write-Host '    Command could not be parsed; remove this one manually.' -ForegroundColor Yellow
    }
    if ($status -eq 'timeout') {
        Write-Host ("    Timed out after {0} s; process stopped." -f $TimeoutSeconds) -ForegroundColor Yellow
    }
    if ($status -eq 'start-failed') {
        Write-Host ("    Could not start the uninstaller: {0}" -f $uninstallResult.ErrorMessage) -ForegroundColor Red
    }
    if ($status -eq 'completed' -and $stillPresent) {
        Write-Host '    Registry entry still present after the uninstaller finished.' -ForegroundColor Yellow
    }

    Write-Host ("    Status: {0}" -f $status)

    $results.Add([pscustomobject]@{
        Name            = $entry.Name
        Version         = $entry.Version
        Publisher       = $entry.Publisher
        Action          = 'REMOVE'
        Reason          = ''
        Method          = (Get-UninstallMethod $entry)
        Status          = $status
        ExitCode        = $exitCode
        KeyStillPresent = $stillPresent
        Timestamp       = (Get-Date -Format 'yyyy-MM-dd HH:mm:ss')
    })
}

foreach ($row in $reportRows) {
    if ($row.Action -eq 'KEEP') {
        $results.Add([pscustomobject]@{
            Name            = $row.Name
            Version         = $row.Version
            Publisher       = $row.Publisher
            Action          = 'KEEP'
            Reason          = $row.Reason
            Method          = ''
            Status          = 'kept'
            ExitCode        = ''
            KeyStillPresent = ''
            Timestamp       = (Get-Date -Format 'yyyy-MM-dd HH:mm:ss')
        })
    }
}

$results | Export-Csv -Path $ReportPath -NoTypeInformation -Encoding UTF8

$done = @($results | Where-Object { $_.Status -eq 'completed' })
$attention = @($results | Where-Object { $_.Status -in @('timeout', 'start-failed', 'manual-required') })

Write-Host ''
Write-Host ("Finished. Uninstalled: {0}   Needs attention: {1}   Report: {2}" -f $done.Count, $attention.Count, $ReportPath)

if ($attention.Count -gt 0) {
    $attention | Format-Table -AutoSize -Property Name, Status, ExitCode | Out-Host
}
