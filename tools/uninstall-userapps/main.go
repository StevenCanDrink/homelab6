// Command uninstall-userapps packages Uninstall-UserApps.ps1 into a single
// console executable. `go build` produces uninstall-userapps.exe.
//
// The embedded script is extracted to a temporary directory at run time and
// executed with Windows PowerShell. Without -Execute the executable is a
// read-only dry run and needs no elevation. With -Execute it re-launches
// itself through the UAC prompt and then runs the uninstaller.
//
// This program contains only the standalone uninstaller script. It has no
// persistence, no Defender exclusions, no file wipes and no UI window.
package main

import (
	"bufio"
	_ "embed"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"syscall"
	"unsafe"
)

//go:embed Uninstall-UserApps.ps1
var scriptText []byte

var (
	advapi32 = syscall.NewLazyDLL("advapi32.dll")
	kernel32 = syscall.NewLazyDLL("kernel32.dll")
	shell32  = syscall.NewLazyDLL("shell32.dll")

	procOpenProcessToken    = advapi32.NewProc("OpenProcessToken")
	procGetTokenInformation = advapi32.NewProc("GetTokenInformation")
	procGetCurrentProcess   = kernel32.NewProc("GetCurrentProcess")
	procShellExecuteW       = shell32.NewProc("ShellExecuteW")
)

const (
	tokenQuery     = 0x0008 // TOKEN_QUERY
	tokenElevation = 20     // TokenElevation information class
	swShowNormal   = 1      // SW_SHOWNORMAL
)

func isElevated() bool {
	process, _, _ := procGetCurrentProcess.Call()

	var token syscall.Handle
	ok, _, _ := procOpenProcessToken.Call(
		process,
		uintptr(tokenQuery),
		uintptr(unsafe.Pointer(&token)),
	)
	if ok == 0 {
		return false
	}
	defer syscall.CloseHandle(token)

	var elevated uint32
	var returned uint32
	ok, _, _ = procGetTokenInformation.Call(
		uintptr(token),
		uintptr(tokenElevation),
		uintptr(unsafe.Pointer(&elevated)),
		uintptr(unsafe.Sizeof(elevated)),
		uintptr(unsafe.Pointer(&returned)),
	)
	return ok != 0 && elevated != 0
}

func argsToString(args []string) string {
	parts := make([]string, len(args))
	for i, arg := range args {
		parts[i] = syscall.EscapeArg(arg)
	}
	return strings.Join(parts, " ")
}

func relaunchElevated() error {
	exePath, err := os.Executable()
	if err != nil {
		return err
	}
	verb, err := syscall.UTF16PtrFromString("runas")
	if err != nil {
		return err
	}
	file, err := syscall.UTF16PtrFromString(exePath)
	if err != nil {
		return err
	}
	params, err := syscall.UTF16PtrFromString(argsToString(os.Args[1:]))
	if err != nil {
		return err
	}
	dir, err := syscall.UTF16PtrFromString(filepath.Dir(exePath))
	if err != nil {
		return err
	}

	ret, _, _ := procShellExecuteW.Call(
		0,
		uintptr(unsafe.Pointer(verb)),
		uintptr(unsafe.Pointer(file)),
		uintptr(unsafe.Pointer(params)),
		uintptr(unsafe.Pointer(dir)),
		uintptr(swShowNormal),
	)
	runtime.KeepAlive(verb)
	runtime.KeepAlive(file)
	runtime.KeepAlive(params)
	runtime.KeepAlive(dir)

	if ret <= 32 {
		return fmt.Errorf("ShellExecute returned %d (elevation cancelled or failed)", ret)
	}
	return nil
}

func hasParam(args []string, name string) bool {
	lowerName := strings.ToLower(name)
	for _, arg := range args {
		lower := strings.ToLower(arg)
		if lower == lowerName ||
			strings.HasPrefix(lower, lowerName+"=") ||
			strings.HasPrefix(lower, lowerName+":") {
			return true
		}
	}
	return false
}

func waitIfDoubleClicked() {
	if len(os.Args) != 1 {
		return
	}
	fmt.Print("Press Enter to exit...")
	bufio.NewReader(os.Stdin).ReadString('\n')
}

func fail(message string, args ...any) {
	fmt.Fprintf(os.Stderr, message+"\n", args...)
	waitIfDoubleClicked()
	os.Exit(1)
}

func main() {
	args := os.Args[1:]

	if hasParam(args, "-Execute") && !isElevated() {
		if err := relaunchElevated(); err != nil {
			fail("Cannot elevate: %v", err)
		}
		return
	}

	exePath, err := os.Executable()
	if err != nil {
		fail("Cannot determine exe path: %v", err)
	}
	exeDir := filepath.Dir(exePath)

	if !hasParam(args, "-ReportPath") {
		args = append(args, "-ReportPath", filepath.Join(exeDir, "uninstall-report.csv"))
	}

	tempDir, err := os.MkdirTemp("", "uninstall-userapps-")
	if err != nil {
		fail("Cannot create temp dir: %v", err)
	}
	defer os.RemoveAll(tempDir)

	scriptPath := filepath.Join(tempDir, "Delpro.ps1")
	if err := os.WriteFile(scriptPath, scriptText, 0o600); err != nil {
		fail("Cannot extract script: %v", err)
	}

	psArgs := append([]string{
		"-NoProfile", "-ExecutionPolicy", "Bypass", "-File", scriptPath,
	}, args...)

	cmd := exec.Command("powershell.exe", psArgs...)
	cmd.Stdin = os.Stdin
	cmd.Stdout = os.Stdout
	cmd.Stderr = os.Stderr

	exitCode := 0
	if runErr := cmd.Run(); runErr != nil {
		if exitErr, ok := runErr.(*exec.ExitError); ok {
			exitCode = exitErr.ExitCode()
		} else {
			fmt.Fprintf(os.Stderr, "Cannot run PowerShell: %v\n", runErr)
			exitCode = 1
		}
	}

	waitIfDoubleClicked()
	os.Exit(exitCode)
}
