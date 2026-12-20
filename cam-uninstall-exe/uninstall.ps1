# imonitor-agent uninstaller (Windows).
#
# Removes the service, the helper/sampler processes, both install locations,
# the stored access token and any shortcuts/registry entries left behind.
#
# The organization's uninstall password is required and verified online
# against the desktop API before anything is removed. The password is set by
# the organization admin (Admin -> account menu -> Uninstall password) and is
# never stored by this script.
#
# Run it elevated (the script re-launches itself through UAC when needed):
#   powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\uninstall.ps1
# Employees can double-click uninstall.cmd, which does the same.
# The script hides its console and uses example.ps1-style forms for the UI.

[CmdletBinding()]
param(
    [string]$ServerUrl,
    [string]$Email,
    [string]$DeviceId,
    [string]$Password,
    [switch]$Silent,
    [switch]$DryRun
)

$ErrorActionPreference = 'Continue'
$script:exitCode = 0

if (-not $Silent) {
    Add-Type -AssemblyName System.Windows.Forms
    Add-Type -AssemblyName System.Drawing
}

# The uninstaller is a form application; hide the console window even when the
# script is started without -WindowStyle Hidden (for example a double-clicked
# uninstall.cmd).
function Hide-Console {
    try {
        if (-not ('ConsoleWindow' -as [type])) {
            Add-Type @"
using System;
using System.Runtime.InteropServices;
public static class ConsoleWindow {
    [DllImport("kernel32.dll")] public static extern IntPtr GetConsoleWindow();
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
}
"@
        }
        $handle = [ConsoleWindow]::GetConsoleWindow()
        if ($handle -ne [IntPtr]::Zero) {
            [ConsoleWindow]::ShowWindow($handle, 0) | Out-Null
        }
    } catch { }
}
if (-not $Silent) { Hide-Console }

function Test-Admin {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

if (-not (Test-Admin)) {
    if ($Silent) {
        [Console]::Error.WriteLine('Administrator permission is required to remove the agent.')
        exit 1
    }
    try {
        $arguments = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-WindowStyle', 'Hidden', '-File', ('"' + $PSCommandPath + '"'))
        if ($DryRun) { $arguments += '-DryRun' }
        Start-Process -FilePath 'powershell.exe' -Verb RunAs -ArgumentList $arguments
    } catch {
        [System.Windows.Forms.MessageBox]::Show('Administrator permission is required to remove the agent.', 'iMonitor uninstall') | Out-Null
    }
    exit
}

function Show-PasswordDialog {
    param([string]$Title, [string]$Prompt)

    if ($Silent) { return $Password }

    $form = New-Object System.Windows.Forms.Form
    $form.Text = $Title
    $form.Size = New-Object System.Drawing.Size(440, 190)
    $form.StartPosition = 'CenterScreen'
    $form.FormBorderStyle = 'FixedDialog'
    $form.MaximizeBox = $false
    $form.MinimizeBox = $false
    $form.Topmost = $true

    $label = New-Object System.Windows.Forms.Label
    $label.Text = $Prompt
    $label.Location = New-Object System.Drawing.Point(16, 16)
    $label.Size = New-Object System.Drawing.Size(400, 34)
    $form.Controls.Add($label)

    $box = New-Object System.Windows.Forms.TextBox
    $box.Location = New-Object System.Drawing.Point(16, 54)
    $box.Size = New-Object System.Drawing.Size(392, 26)
    $box.UseSystemPasswordChar = $true
    $form.Controls.Add($box)

    $ok = New-Object System.Windows.Forms.Button
    $ok.Text = 'Uninstall'
    $ok.Location = New-Object System.Drawing.Point(228, 96)
    $ok.Size = New-Object System.Drawing.Size(88, 30)
    $ok.DialogResult = [System.Windows.Forms.DialogResult]::OK
    $form.Controls.Add($ok)

    $cancel = New-Object System.Windows.Forms.Button
    $cancel.Text = 'Cancel'
    $cancel.Location = New-Object System.Drawing.Point(322, 96)
    $cancel.Size = New-Object System.Drawing.Size(88, 30)
    $cancel.DialogResult = [System.Windows.Forms.DialogResult]::Cancel
    $form.Controls.Add($cancel)

    $form.AcceptButton = $ok
    $form.CancelButton = $cancel
    $form.Add_Shown({ $box.Focus() })

    $result = $form.ShowDialog()
    $value = $box.Text
    $form.Dispose()
    if ($result -ne [System.Windows.Forms.DialogResult]::OK) { return $null }
    return $value
}

function Show-Message {
    param([string]$Text, [string]$Title = 'iMonitor uninstall', [string]$Icon = 'Information')
    if ($Silent) {
        if ($Icon -eq 'Error') { [Console]::Error.WriteLine($Text) } else { Write-Output $Text }
        return
    }
    [System.Windows.Forms.MessageBox]::Show($Text, $Title, [System.Windows.Forms.MessageBoxButtons]::OK, $Icon) | Out-Null
}



# ---------- Installed-state check ----------
# An orchestrator may call this script after an install that never completed.
# If no service, install directory, data directory or agent process exists,
# there is nothing to remove; report it instead of failing on the password.
$installed = $false
try {
    sc.exe qc imonitor-agent 2>$null | Out-Null
    if ($LASTEXITCODE -eq 0) { $installed = $true }
} catch { }
if (-not $installed -and (Test-Path (Join-Path $env:ProgramFiles 'imonitor'))) { $installed = $true }
if (-not $installed -and (Test-Path (Join-Path $env:ProgramData 'imonitor'))) { $installed = $true }
if (-not $installed -and (Get-Process -Name 'imonitor-agent', 'imonitor-helper' -ErrorAction SilentlyContinue)) { $installed = $true }
if (-not $installed) {
    Show-Message 'The iMonitor agent is not installed on this computer. Nothing to remove.' 'iMonitor uninstall' 'Information'
    exit 0
}

# ---------- Organization configuration ----------
# Read the deployed agent identity. The organization uninstall password is
# verified online before anything is removed. A silent run without a usable
# configuration, or without -Password, removes the agent locally and says so:
# a stalled install must not leave an unremovable orphan.
$dataDir = Join-Path $env:ProgramData 'imonitor'
$configCandidates = @(
    (Join-Path $dataDir 'agent.json'),
    (Join-Path $env:ProgramFiles 'imonitor\agent.json'),
    (Join-Path $PSScriptRoot 'agent.json')
)
$configPath = $configCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
$config = $null
if ($configPath) {
    try { $config = Get-Content $configPath -Raw | ConvertFrom-Json } catch { $config = $null }
}
if ($config) {
    if (-not $ServerUrl) { $ServerUrl = $config.server_url }
    if (-not $Email) { $Email = $config.email }
    if (-not $DeviceId) { $DeviceId = $config.device_id }
}

$verified = $false
$canVerify = [bool]($ServerUrl -and $Email -and $DeviceId)
if ($canVerify -and $Silent -and -not $Password) {
    Show-Message 'No uninstall password was supplied; the agent will be removed locally and the organization password will not be verified.' 'iMonitor uninstall' 'Warning'
    $canVerify = $false
}
if (-not $canVerify -and -not $Silent) {
    if (-not $configPath) {
        Show-Message 'Agent configuration was not found. The organization uninstall password cannot be verified, so nothing was removed.' 'iMonitor uninstall' 'Error'
    } else {
        Show-Message 'Agent configuration is incomplete (server_url/email/device_id). Nothing was removed.' 'iMonitor uninstall' 'Error'
    }
    exit 1
}
if (-not $canVerify -and $Silent) {
    Show-Message 'Agent configuration is missing or incomplete; the organization password will not be verified.' 'iMonitor uninstall' 'Warning'
}

if ($canVerify) {
    try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 } catch { }
    $verifyUrl = ($ServerUrl.TrimEnd('/')) + '/api/v3/agent-uninstall-verify'

    $attempts = 3
    if ($Silent) { $attempts = 1 }
    for ($attempt = 1; $attempt -le $attempts; $attempt++) {
        $password = Show-PasswordDialog 'Uninstall password' 'Enter the organization uninstall password to remove the agent:'
        if ($null -eq $password) { exit 1 }
        if ([string]::IsNullOrWhiteSpace($password)) {
            if ($Silent) { exit 1 }
            continue
        }

        # delete_user: the server removes the device user/employee so the next
        # install registers a new one. A dry run must never delete server data.
        $body = @{ email = $Email; device_id = $DeviceId; password = $password; delete_user = (-not $DryRun) } | ConvertTo-Json -Compress
        try {
            $response = Invoke-RestMethod -Uri $verifyUrl -Method Post -ContentType 'application/json' -Body $body -TimeoutSec 20
            if ($response -and $response.data -eq $true) { $verified = $true; break }
            Show-Message 'The uninstall password is incorrect.' 'iMonitor uninstall' 'Error'
        } catch {
            $message = 'Could not verify the uninstall password. Check the network connection and try again.'
            try {
                $payload = $_.ErrorDetails.Message | ConvertFrom-Json
                if ($payload.message) { $message = $payload.message }
            } catch { }
            if ($message -match 'Too many attempts|not configured|Invalid device|expired') {
                Show-Message $message 'iMonitor uninstall' 'Error'
                exit 1
            }
            Show-Message $message 'iMonitor uninstall' 'Error'
        }
    }
    if (-not $verified) { exit 1 }
}

# ---------- Cleanup ----------
$installDirCandidates = @((Join-Path $env:ProgramFiles 'imonitor'))
$serviceExe = $null
try {
    $qc = sc.exe qc imonitor-agent 2>$null
    foreach ($line in $qc) {
        if ($line -match 'BINARY_PATH_NAME\s*:\s*(.+)$') {
            $bin = $Matches[1].Trim().Trim('"')
            if ($bin) {
                $serviceExe = $bin
                $dir = Split-Path $bin -Parent
                if ($dir) { $installDirCandidates = @($dir) + $installDirCandidates }
            }
        }
    }
} catch { }

if ($DryRun) {
    $dryText = 'Dry run only; nothing was removed.'
    if ($verified) { $dryText = 'Password verified. ' + $dryText }
    Show-Message ($dryText + "`n`nInstall dir: " + (($installDirCandidates | Select-Object -First 1)) + "`nData dir: " + (Join-Path $env:ProgramData 'imonitor')) 'iMonitor uninstall' 'Information'
    exit 0
}

# The service revives itself after a stop. Flag the machine so this uninstall's
# stop sticks; the flag is administrator-only and removed after removal.
try {
    New-Item -Path 'HKLM:\SOFTWARE\iMonitor' -Force | Out-Null
    New-ItemProperty -Path 'HKLM:\SOFTWARE\iMonitor' -Name 'NoRevive' -Value 1 -PropertyType DWord -Force | Out-Null
} catch { }

# Stop the service first. This also terminates the user-session helper the
# service owns; the helper is what records activity/keystrokes.
try { sc.exe stop imonitor-agent | Out-Null } catch { }
for ($i = 0; $i -lt 20; $i++) {
    Start-Sleep -Milliseconds 500
    $state = (sc.exe query imonitor-agent 2>$null) -join "`n"
    if ($LASTEXITCODE -ne 0 -or $state -match 'STOPPED') { break }
}

# Clear the access token from the credential vault. The service stored it as
# SYSTEM under the go-keyring name "imonitor-agent:access-token"; clearing by
# name also works on installs whose binary predates the clear-creds command.
try { cmdkey.exe /delete:"imonitor-agent:access-token" | Out-Null } catch { }
$taskName = 'imonitor-clear-creds-' + $PID
$taskRun = 'cmdkey.exe /delete:"imonitor-agent:access-token"'
try {
    schtasks.exe /create /tn $taskName /tr $taskRun /sc once /st 00:00 /ru SYSTEM /rl HIGHEST /f | Out-Null
    schtasks.exe /run /tn $taskName | Out-Null
    Start-Sleep -Seconds 3
    schtasks.exe /delete /tn $taskName /f | Out-Null
} catch { }

try { sc.exe delete imonitor-agent | Out-Null } catch { }

# Any process still running from the install directory blocks deletion. The
# agent and its sampler replace their own process DACL on start (Everyone:
# query/synchronize only), so Task Manager, Kill() and Stop-Process all fail
# with "Access denied" and a sampler orphaned by an unclean service exit keeps
# running. Enable SeDebugPrivilege (the uninstaller is elevated), with the
# process owner's implicit WRITE_DAC as a fallback for the same-user case.
if (-not ('AgentKill' -as [type])) {
    Add-Type @"
using System;
using System.Runtime.InteropServices;

public static class AgentKill {
    const uint PROCESS_TERMINATE = 0x0001;
    const uint PROCESS_QUERY_LIMITED_INFORMATION = 0x1000;
    const uint WRITE_DAC = 0x00040000;
    const uint TOKEN_ADJUST_PRIVILEGES = 0x0020;
    const uint TOKEN_QUERY = 0x0008;
    const uint SE_PRIVILEGE_ENABLED = 0x0002;
    const uint ERROR_NOT_ALL_ASSIGNED = 1300;
    const int SE_KERNEL_OBJECT = 6;
    const uint DACL_SECURITY_INFORMATION = 0x00000004;

    [StructLayout(LayoutKind.Sequential)]
    struct LUID { public uint LowPart; public int HighPart; }
    [StructLayout(LayoutKind.Sequential)]
    struct LUID_AND_ATTRIBUTES { public LUID Luid; public uint Attributes; }
    [StructLayout(LayoutKind.Sequential)]
    struct TOKEN_PRIVILEGES { public uint PrivilegeCount; public LUID_AND_ATTRIBUTES Privilege; }

    [DllImport("advapi32.dll", SetLastError = true)]
    static extern bool OpenProcessToken(IntPtr process, uint access, out IntPtr token);
    [DllImport("advapi32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    static extern bool LookupPrivilegeValue(string system, string name, out LUID luid);
    [DllImport("advapi32.dll", SetLastError = true)]
    static extern bool AdjustTokenPrivileges(IntPtr token, bool disableAll,
        ref TOKEN_PRIVILEGES state, uint length, IntPtr previous, IntPtr returnLength);
    [DllImport("advapi32.dll", SetLastError = true)]
    static extern uint SetSecurityInfo(IntPtr handle, int objectType, uint securityInfo,
        IntPtr owner, IntPtr group, IntPtr dacl, IntPtr sacl);
    [DllImport("kernel32.dll")]
    static extern IntPtr GetCurrentProcess();
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern IntPtr OpenProcess(uint access, bool inherit, int pid);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool TerminateProcess(IntPtr process, uint exitCode);
    [DllImport("kernel32.dll")]
    static extern bool CloseHandle(IntPtr handle);

    public static bool EnableDebugPrivilege() {
        IntPtr token;
        if (!OpenProcessToken(GetCurrentProcess(), TOKEN_ADJUST_PRIVILEGES | TOKEN_QUERY, out token))
            return false;
        try {
            LUID luid;
            if (!LookupPrivilegeValue(null, "SeDebugPrivilege", out luid))
                return false;
            TOKEN_PRIVILEGES state = new TOKEN_PRIVILEGES();
            state.PrivilegeCount = 1;
            state.Privilege.Luid = luid;
            state.Privilege.Attributes = SE_PRIVILEGE_ENABLED;
            if (!AdjustTokenPrivileges(token, false, ref state, 0, IntPtr.Zero, IntPtr.Zero))
                return false;
            // AdjustTokenPrivileges succeeds but sets 1300 when the privilege
            // is not held (for example a non-elevated caller).
            return Marshal.GetLastWin32Error() != ERROR_NOT_ALL_ASSIGNED;
        } finally {
            CloseHandle(token);
        }
    }

    public static int Kill(int pid) {
        IntPtr h = OpenProcess(PROCESS_TERMINATE | PROCESS_QUERY_LIMITED_INFORMATION, false, pid);
        if (h == IntPtr.Zero) {
            // Owner fallback: the owner is implicitly granted WRITE_DAC.
            // Clearing the DACL (NULL = allow all) lets the reopen succeed.
            IntPtr d = OpenProcess(WRITE_DAC | PROCESS_QUERY_LIMITED_INFORMATION, false, pid);
            if (d == IntPtr.Zero)
                return Marshal.GetLastWin32Error();
            SetSecurityInfo(d, SE_KERNEL_OBJECT, DACL_SECURITY_INFORMATION,
                IntPtr.Zero, IntPtr.Zero, IntPtr.Zero, IntPtr.Zero);
            CloseHandle(d);
            h = OpenProcess(PROCESS_TERMINATE | PROCESS_QUERY_LIMITED_INFORMATION, false, pid);
            if (h == IntPtr.Zero)
                return Marshal.GetLastWin32Error();
        }
        try {
            if (TerminateProcess(h, 1))
                return 0;
            return Marshal.GetLastWin32Error();
        } finally {
            CloseHandle(h);
        }
    }
}
"@
}
[AgentKill]::EnableDebugPrivilege() | Out-Null

$killFailed = @()
for ($pass = 0; $pass -lt 5; $pass++) {
    $failed = @()
    foreach ($name in @('imonitor-agent', 'imonitor-helper')) {
        Get-Process -Name $name -ErrorAction SilentlyContinue | ForEach-Object {
            $code = [AgentKill]::Kill($_.Id)
            if ($code -ne 0) { $failed += "$name pid=$($_.Id) error=$code" }
        }
    }
    if ($failed.Count -eq 0) { $killFailed = @(); break }
    $killFailed = $failed
    Start-Sleep -Milliseconds 500
}
Start-Sleep -Milliseconds 500

function Remove-PathWithRetry {
    param([string]$Path)
    if (-not (Test-Path $Path)) { return $true }
    for ($i = 0; $i -lt 10; $i++) {
        try {
            Remove-Item -LiteralPath $Path -Recurse -Force -ErrorAction Stop
            return $true
        } catch {
            Start-Sleep -Milliseconds 800
        }
    }
    return $false
}

# Keep the device identity for the next install. The verified uninstall
# deleted the server user/employee, so a reinstall registers a new user under
# the same device GUID/email. R2 screenshot folders are keyed by that email,
# so the employee's existing folder is reused; nothing on R2 is removed.
try {
    $agentJsonPath = Join-Path $dataDir 'agent.json'
    if (Test-Path $agentJsonPath) {
        Copy-Item -LiteralPath $agentJsonPath -Destination (Join-Path $env:ProgramData 'imonitor-identity.json') -Force
    }
} catch { }

$leftovers = @()
foreach ($dir in ($installDirCandidates | Select-Object -Unique)) {
    if ($dir -and (Test-Path $dir)) {
        if (-not (Remove-PathWithRetry $dir)) { $leftovers += $dir }
    }
}
foreach ($path in @((Join-Path $env:ProgramData 'imonitor'))) {
    if (Test-Path $path) {
        if (-not (Remove-PathWithRetry $path)) { $leftovers += $path }
    }
}

# Shortcuts (public/current user desktop and start menu).
$shortcutRoots = @(
    (Join-Path $env:ProgramData 'Microsoft\Windows\Start Menu\Programs'),
    (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'),
    (Join-Path $env:PUBLIC 'Desktop'),
    (Join-Path $env:USERPROFILE 'Desktop')
)
$shell = New-Object -ComObject WScript.Shell
foreach ($root in $shortcutRoots) {
    if (-not (Test-Path $root)) { continue }
    Get-ChildItem -Path $root -Filter '*.lnk' -Recurse -ErrorAction SilentlyContinue | ForEach-Object {
        try {
            $target = $shell.CreateShortcut($_.FullName).TargetPath
            if ($_.Name -match 'imonitor' -or $target -match 'imonitor') {
                Remove-Item -LiteralPath $_.FullName -Force -ErrorAction SilentlyContinue
            }
        } catch { }
    }
}

# Programs-and-features entries and any Run key referencing the agent.
$uninstallKeys = @(
    'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*',
    'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*',
    'HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*'
)
foreach ($key in $uninstallKeys) {
    Get-ItemProperty -Path $key -ErrorAction SilentlyContinue | ForEach-Object {
        $display = [string]$_.DisplayName + [string]$_.DisplayIcon + [string]$_.UninstallString
        if ($display -match 'imonitor') {
            Remove-Item -LiteralPath $_.PSPath -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
}
foreach ($runKey in @('HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Run', 'HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\Run')) {
    try {
        $props = Get-ItemProperty -Path $runKey -ErrorAction SilentlyContinue
        if ($props) {
            $props.PSObject.Properties | Where-Object { $_.Value -is [string] -and $_.Value -match 'imonitor' } | ForEach-Object {
                Remove-ItemProperty -Path $runKey -Name $_.Name -Force -ErrorAction SilentlyContinue
            }
        }
    } catch { }
}

# The self-recovery flag is only needed until the service is gone.
try { Remove-Item -Path 'HKLM:\SOFTWARE\iMonitor' -Recurse -Force -ErrorAction SilentlyContinue } catch { }

# Scheduled tasks (including update helpers) and leftover firewall rules.
try {
    Get-ScheduledTask -ErrorAction SilentlyContinue | Where-Object { $_.TaskName -match 'imonitor' } | ForEach-Object {
        Unregister-ScheduledTask -TaskName $_.TaskName -Confirm:$false -ErrorAction SilentlyContinue
    }
} catch { }
try {
    Get-NetFirewallRule -ErrorAction SilentlyContinue | Where-Object { $_.DisplayName -match 'imonitor' } | ForEach-Object {
        Remove-NetFirewallRule -Name $_.Name -ErrorAction SilentlyContinue
    }
} catch { }

function Schedule-DeleteOnReboot {
    param([string]$Path)
    if (-not (Test-Path $Path)) { return }
    if (-not ('RebootDelete' -as [type])) {
        Add-Type @"
using System;
using System.Runtime.InteropServices;
public static class RebootDelete {
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    public static extern bool MoveFileEx(string existing, string target, int flags);
}
"@
    }
    if (Test-Path -PathType Container $Path) {
        Get-ChildItem -LiteralPath $Path -Recurse -Force -ErrorAction SilentlyContinue |
            Sort-Object FullName -Descending |
            ForEach-Object { [RebootDelete]::MoveFileEx($_.FullName, $null, 4) | Out-Null }
    }
    [RebootDelete]::MoveFileEx($Path, $null, 4) | Out-Null
}

$processWarning = ''
if ($killFailed.Count -gt 0) {
    $processWarning = "`n`nThese agent processes could not be stopped and keep running until Windows restarts:`n" + ($killFailed -join "`n")
}
if ($leftovers.Count -gt 0) {
    foreach ($path in $leftovers) { Schedule-DeleteOnReboot $path }
    Show-Message ("The agent service was removed. Some files were still locked and will be deleted on the next restart:`n" + ($leftovers -join "`n") + $processWarning) 'iMonitor uninstall' 'Warning'
} else {
    Show-Message ('The iMonitor agent was removed from this computer.' + $processWarning) 'iMonitor uninstall' 'Information'
}
exit 0
