// iMonitor uninstaller: runs the embedded uninstall.ps1 through Windows
// PowerShell, forwarding all command-line arguments (-Silent, -DryRun,
// -ServerUrl, -Email, -DeviceId, -Password) and the script's exit code.
//
// Admin is required before this program starts: app.manifest carries
// requestedExecutionLevel=requireAdministrator and is compiled into
// rsrc_windows_amd64.syso, so Windows shows the UAC prompt on launch.
// The script's own non-admin self-relaunch path is therefore never reached.
package main

import (
	_ "embed"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
	"unsafe"
)

//go:embed uninstall.ps1
var uninstallScript []byte

const createNoWindow = 0x08000000

func main() {
	args := os.Args[1:]
	silent := isSilent(args)

	// Manifest enforces elevation before start; this is the runtime backstop:
	// without an elevated token nothing is launched.
	if !isElevated() {
		fatal(silent, "Administrator permission is required to run the uninstaller.")
	}
	// One uninstaller at a time. Double-clicking while PowerShell is still
	// starting used to stack identical centered dialogs, so Cancel appeared to
	// need one click per copy.
	if alreadyRunning() {
		return
	}

	dir, err := os.MkdirTemp("", "imonitor-uninstall-*")
	if err != nil {
		fatal(silent, "Could not create a temporary folder: "+err.Error())
	}
	defer os.RemoveAll(dir)

	scriptPath := filepath.Join(dir, "uninstall.ps1")
	if err := os.WriteFile(scriptPath, uninstallScript, 0o600); err != nil {
		fatal(silent, "Could not write the uninstall script: "+err.Error())
	}

	// Absolute path: the process is elevated, so PATH lookup could be hijacked.
	powershell := filepath.Join(os.Getenv("SystemRoot"), "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
	// No -WindowStyle Hidden and no SysProcAttr.HideWindow: both set
	// STARTUPINFO.wShowWindow=SW_HIDE, which WinForms honours on its first
	// form, leaving the password dialog created but invisible.
	// CREATE_NO_WINDOW alone gives PowerShell no console window.
	psArgs := append([]string{
		"-NoProfile", "-ExecutionPolicy", "Bypass", "-File", scriptPath,
	}, args...)

	cmd := exec.Command(powershell, psArgs...)
	if silent {
		cmd.Stdout, cmd.Stderr = silentStdio()
	}
	cmd.SysProcAttr = &syscall.SysProcAttr{CreationFlags: createNoWindow}

	if err := cmd.Run(); err != nil {
		if exitErr, ok := err.(*exec.ExitError); ok {
			os.Exit(exitErr.ExitCode())
		}
		fatal(silent, "Could not start Windows PowerShell: "+err.Error())
	}
}

func isElevated() bool {
	advapi32 := syscall.NewLazyDLL("advapi32.dll")
	kernel32 := syscall.NewLazyDLL("kernel32.dll")
	cur, _ := syscall.GetCurrentProcess()
	var token syscall.Handle
	if r, _, _ := advapi32.NewProc("OpenProcessToken").Call(uintptr(cur), 0x0008 /*TOKEN_QUERY*/, uintptr(unsafe.Pointer(&token))); r == 0 {
		return false
	}
	defer kernel32.NewProc("CloseHandle").Call(uintptr(token))
	var elevated uint32
	var size uint32
	r, _, _ := advapi32.NewProc("GetTokenInformation").Call(uintptr(token), 20 /*TokenElevation*/,
		uintptr(unsafe.Pointer(&elevated)), uintptr(unsafe.Sizeof(elevated)), uintptr(unsafe.Pointer(&size)))
	return r != 0 && elevated != 0
}

// alreadyRunning takes a session-global mutex; the handle stays open for the
// process lifetime, so the kernel releases it on exit.
func alreadyRunning() bool {
	kernel32 := syscall.NewLazyDLL("kernel32.dll")
	name, _ := syscall.UTF16PtrFromString(`Global\iMonitorAgentUninstall`)
	h, _, err := kernel32.NewProc("CreateMutexW").Call(0, 0, uintptr(unsafe.Pointer(name)))
	if h == 0 {
		return false
	}
	return err == syscall.Errno(183) // ERROR_ALREADY_EXISTS
}

// isSilent mirrors the script's [switch]$Silent binding (PowerShell is case-insensitive).
func isSilent(args []string) bool {
	for _, a := range args {
		if strings.EqualFold(a, "-Silent") || strings.EqualFold(a, "/Silent") {
			return true
		}
	}
	return false
}

// silentStdio returns writers for the script's console output in -Silent mode.
// This is a GUI-subsystem exe, so a console exists only when launched from one
// (or when stdout/stderr were redirected); in that case attach to the parent
// console and write to it, otherwise discard.
func silentStdio() (io.Writer, io.Writer) {
	if _, err := os.Stdout.Stat(); err == nil {
		return os.Stdout, os.Stderr
	}
	kernel32 := syscall.NewLazyDLL("kernel32.dll")
	if ok, _, _ := kernel32.NewProc("AttachConsole").Call(0xFFFFFFFF); ok != 0 {
		if conout, err := os.OpenFile("CONOUT$", os.O_WRONLY, 0); err == nil {
			return conout, conout
		}
	}
	return io.Discard, io.Discard
}

func fatal(silent bool, msg string) {
	if silent {
		fmt.Fprintln(os.Stderr, msg)
	} else {
		user32 := syscall.NewLazyDLL("user32.dll")
		title, _ := syscall.UTF16PtrFromString("iMonitor uninstall")
		text, _ := syscall.UTF16PtrFromString(msg)
		user32.NewProc("MessageBoxW").Call(0,
			uintptr(unsafe.Pointer(text)), uintptr(unsafe.Pointer(title)), 0x10) // MB_ICONERROR
	}
	os.Exit(1)
}
