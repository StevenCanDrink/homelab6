# clickBye8K-final.exe — reverse-engineering report

Analyzed artifact: `D:\Documents\REA\clickBye8K-final.exe`
SHA-256: `32a6457167d811e501732d4d70c10146d78ef76c75296617ac29985c3698b403` (145,408 bytes)
Same hash as the copy on `C:\Users\Six\Desktop`.

## Verdict

This is a destructive data-wiper presented as a tiny trash-cleaner utility. It is a .NET
WinForms executable whose only real logic is an embedded PowerShell script (`Delpro.ps1`,
10,417 bytes) that it runs in-process. The script installs persistence (scheduled task
`Delpro`, at logon, highest privileges), adds a Windows Defender folder exclusion, and then
waits behind a 100x40 window titled `Pro-KEVIN-KJC` with a single button labeled `XÓA`
(Vietnamese for "delete"). Pressing the button wipes every user profile's personal data and
quick-formats every non-system fixed drive. There is no network code anywhere in the sample.

The destructive path is click-triggered only. Persistence is established at every launch.

## Identity

| Field | Value |
|---|---|
| File type | PE32, GUI subsystem, .NET (CLI) assembly, AnyCPU, 3 sections |
| Runtime | .NET Framework 4.0 (metadata v4.0.30319), no strong name |
| Assembly / module | `Delpro` / `Delpro.exe` |
| MVID | `311192e0-5f2e-4e3c-b455-7c09f03acfbd` |
| PE TimeDateStamp | `0x6ABF8F70` = 2026-10-02 11:03:12 UTC |
| Entry point | `ModuleNameSpace.MainApp::Main` (token 0x06000072), `[STAThread]` |
| Assembly attributes | Title/Product/Company/Description all empty |
| References | mscorlib, System, System.Drawing, System.Windows.Forms, System.Management.Automation 3.0.0.0 |
| PE resources | Icon (10 PNG images, black trash can), manifest `asInvoker`, RT_VERSION |
| Embedded managed resource | `Delpro.ps1`, 10,417 bytes, SHA-256 `29c9ff02f98f35be5ab4c0c9ab65c4c7b3551f5a16d603eb851a8254cb7d8229` |

REA evidence: artifact `ev_f4a6eb5539c81de3aba460a6d7ce2cef8339ddc35d60c7d23d2248cbacf58897`,
managed members `ev_96e8ea4431e2f1031eede7ff17c68abe4e43ba8afc919e27fdf0cf4bcbcd1c72`,
resource row `ev_f6162e62c7f62e55fed70746ef742828a6cd48d4e9b86035d924060981408631`,
PE resources `ev_fecdf798d766df3818ee1e354392862253b70e09870ce0ac0b391b822ed25fe4`.

## Architecture

Two layers:

1. **Managed launcher (C#).** A PowerShell host implementation — class names `MainApp`,
   `MainModule`, `MainModuleUI`, `MainModuleRawUI`, `Input_Box`, `Choice_Box`,
   `ReadKey_Box`, `Progress_Form`, `Credential_Form`, `ConsoleColorProxy` — matching the
   public "PSHost" sample by Richard L. McCutchen (inference from class structure and
   command-line syntax; no source is shipped in the file). The `Main` IL shows exactly:
   - parse host arguments `-wait`, `-extract:<file>`, `-end`, `-?`, `-detailed`,
     `-examples`, `-full`, `-debug` (calls `Debugger.Launch()`);
   - open a STA runspace, set `$ScriptRoot` to the exe directory;
   - `Assembly.GetExecutingAssembly().GetManifestResourceStream("Delpro.ps1")`,
     read it as UTF-8, `PowerShell.AddScript(script)`, run it with `BeginInvoke`;
   - `-extract:<file>` writes the embedded script with `File.WriteAllText` and returns
     **before** any script is added or executed.
   The launcher itself performs no persistence, file drops, or network I/O.

2. **Embedded PowerShell payload (`Delpro.ps1`, exact bytes extracted and hash-verified).**
   All behavior lives here.

## Payload behavior (script line numbers from extracted Delpro.ps1)

Startup (every launch):

1. Line 5: `Start-Sleep -Seconds 3` — stabilisation delay.
2. Lines 8–28: get own exe path; if not running as Administrator, relaunch itself with
   `Start-Process -Verb RunAs` (UAC prompt) and exit.
3. Lines 30–47: if scheduled task `Delpro` does not exist, register it:
   action = this exe, trigger = AtLogOn, `-RunLevel Highest`. Observed locally: UserId
   `Six`, LogonType Interactive, RunLevel Highest, state Ready.
4. Lines 49–61: add the exe's folder to `Add-MpPreference -ExclusionPath` (Defender
   exclusion), suppressed errors.
5. Lines 66–318: define `Run-MyCode` (everything below is nested inside it).
6. Lines 321–359: create a Form 100x40 px at screen position (0,0), `FixedSingle`,
   title `Pro-KEVIN-KJC`, icon = exe icon; one `Fill` button `XÓA`; closing the window is
   canceled and minimized instead; `ShowDialog()`.

On button click (the only destructive trigger):

- Handler (lines 352–355) calls `Clear-AllTaskbarPins`, then `Run-MyCode`.
- Scope quirk: `Clear-AllTaskbarPins` is defined *inside* `Run-MyCode` (confirmed with the
  PowerShell AST), so at click time that first call fails (command not found, silenced by
  `$ErrorActionPreference='SilentlyContinue'`). Execution continues to `Run-MyCode`
  (verified PowerShell behaviour). The taskbar-pin/taskband clearing code therefore never
  runs in this build, and `Run-MyCode` never calls it itself.
- `Run-MyCode` then executes, in order:
  1. Lines 220–271: removes Sticky Notes — `Get-AppxPackage *MicrosoftStickyNotes* -AllUsers`
     and the provisioned package; kills `*Sticky*` processes; silently uninstalls
     "Simple Sticky Notes" from HKLM uninstall keys; deletes leftover install dirs under
     Program Files (x86), `%LOCALAPPDATA%`, `%APPDATA%`; deletes
     `HKCU\Software\Simnet\Simple Sticky Notes` and uninstall keys.
  2. Lines 297–307: enumerates `Get-Volume`; for every volume with `DriveType -eq 'Fixed'`
     whose drive letter is not the system drive, runs
     `cmd /c "format <L>: /fs:NTFS /q /y"` — quick-formats the entire volume.
  3. Line 308 `Kill-Processes`: `taskkill /f` on chrome*, msedge*, firefox*, brave*,
     opera*, coccoc*, telegram*, discord*, zoom*, line*, livechat*, arg*, code*, argmoi*,
     explorer*, zerotier*, tailscale*.
  4. Line 309 `Kill-OfficeApps`: WINWORD, EXCEL, POWERPNT, OUTLOOK, wps, wpp, et.
  5. Line 310 `Clear-OfficeHistoryAllUsers`: deletes contents of
     `%APPDATA%\Microsoft\Office\Recent` and `%APPDATA%\kingsoft\office6` for every profile.
  6. Line 312 `Wipe-Users`, for every profile directory under `C:\Users` except
     Public/Default/Default User/All Users: deletes the *contents* of Desktop, Downloads,
     Documents, Pictures (including the OneDrive variants) and of
     `AppData\Roaming|Local` data folders for Telegram Desktop, Discord, Zoom, LINE,
     plus `AppData\Local\Google` (Chrome), `AppData\Local\Microsoft\Edge`,
     `AppData\Roaming\Mozilla` (Firefox), `AppData\Local\BraveSoftware`, `AppData\Local\CocCoc`.
  7. Line 313 `Kill-VPN`: stops and deletes services ZeroTierOneService, ztvirtual,
     zerotier, tailscale, tailscaled; deletes their install/data folders and service
     registry keys (cuts remote-access/ZeroTier/Tailscale tunnels).
  8. Line 314: empties the Recycle Bin.
  9. Line 315: restarts `explorer.exe`.

Intended-but-unreachable code: `Wipe-DriveRoot` and `Remove-Hard` are defined but never
called; `Clear-AllTaskbarPins` is defined but unreachable from the click path (see above).

## What it does not do

- No network access, no URLs, no C2, no downloads (no System.Net reference; no URLs in
  script or strings).
- Does not encrypt files or demand payment (not ransomware).
- Does not modify Windows/System32 or Program Files generally, does not delete the system
  drive's root or Windows install; it deletes user-profile content on C: and formats other
  fixed volumes. Removable (USB) and network volumes are not touched (DriveType filter).
- Does not clear Windows event logs or disable Defender; it only adds an exclusion.
- Does not delete itself.

## Behavioural edge cases

- If Windows is installed on a drive other than C:, `C:\Users` enumeration (hardcoded) and
  the "system drive" exclusion use different assumptions; C: would then be a non-system
  fixed volume and would be formatted, while `C:\Users` may not exist.
- `format` on non-NTFS volumes forces NTFS; command failure is ignored (`2>&1 >$null`).
- Exploit/UAC: first manual launch shows a UAC prompt; the scheduled task then runs
  elevated at each logon (as observed: RunLevel Highest).
- Anything the user saves after the wipe is at risk again at next logon only if they click
  the button again; the button reappears every logon.

## Host indicators (IoCs)

- Scheduled task: name `Delpro`, action = path of the exe, trigger AtLogOn, RunLevel
  Highest, registered per user.
- Defender exclusion: the folder containing the exe (added at launch).
- Window: title `Pro-KEVIN-KJC`, 100x40 at top-left, single button `XÓA`.
- Embedded resource name `Delpro.ps1`; assembly/module name `Delpro`; MVID above.
- File hash above. Icon: black trash can (PNG resources).

## Live state on this machine (read-only check)

- Scheduled task **`Delpro` exists and is Ready**, action
  `C:\Users\Six\Desktop\clickBye8K-final.exe`, LogonType Interactive, RunLevel Highest,
  UserId `Six`. The script only creates the task when missing, so it was created by a
  previous run of this sample on this host, not by this analysis.
- `Get-MpPreference` failed with `0x800106ba` (Defender WMI provider unavailable), so the
  exclusion list could not be read; the exclusion (Desktop folder) is expected if Defender
  was active at that time.
- If the button has not been clicked, no wipe has occurred. Remove the task and the exe
  copies if this installation was not deliberate.

Removal (elevated):

```
schtasks /Delete /TN Delpro /F
Remove-MpPreference -ExclusionPath "C:\Users\Six\Desktop"   # only if present
del "C:\Users\Six\Desktop\clickBye8K-final.exe"
del "D:\Documents\REA\clickBye8K-final.exe"
```

## Reproducing the extraction

- The payload was extracted from the managed resource at file offset 0x2E2C (10,417 bytes);
  its SHA-256 matches the ManifestResource hash recorded by REA.
- The launcher's own `-extract:<file>` option dumps the script and returns before
  executing it (per IL of `MainApp::Main`). On an isolated VM:
  `clickBye8K-final.exe -extract:C:\temp\Delpro.ps1`.
- Files produced during this analysis:
  - `analysis/clickBye8K/Delpro.ps1` — exact payload (hash-verified).
  - `analysis/clickBye8K/il.txt` — full MSIL disassembly of all 120 methods with resolved
    tokens (analysis artifact, not original source).
  - `analysis/clickBye8K/ILDump.cs`, `dump_il.ps1` — disassembler used to produce it.
  - `analysis/clickBye8K/icon*.png` — extracted icon resources.

No sample code was executed during this analysis; the assembly was loaded for metadata
reflection only. The PowerShell payload was parsed (AST) but not run.

## Confidence and unknowns

- Observed (exact bytes/IL/resource metadata): identity, hashes, stub behaviour, payload
  text, function nesting, persistence and wipe logic.
- Inferred: the launcher is a copy of the public PSHost sample (class layout and CLI
  syntax); no original-source claim.
- Unknown: distribution channel and intent; whether other builds embed a different script;
  meaning of processes `arg*`/`argmoi*`; Defender exclusion state on this host (query
  failed); when and by whom the task was created.
