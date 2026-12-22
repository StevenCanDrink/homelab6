//! Tauri shell for GoC Lite.
//!
//! On startup it locates the project root (the folder containing `app/`),
//! spawns the Python backend (`python -m app --port 0 --token ...`) and waits
//! for its `GOC_BACKEND_READY {json}` line on stdout.  The connection info is
//! injected into the webview as `window.__GOC_BACKEND__` before the frontend
//! scripts run.  The backend process is terminated when the app exits; it
//! also receives `--parent-pid` so it shuts itself down if the shell is
//! killed abruptly (e.g. during a dev rebuild), preventing stale backends
//! from holding global hotkeys.  Two app commands let the frontend minimize
//! while auto/treo is running and restore the full UI when it stops.  Backend
//! navigation compares x/y and queues manual-style actions: target above
//! prefers double jump / Ctrl+Up, target below prefers Ctrl+Down, and
//! unreachable targets are skipped after a 10s timeout.  Target selection is
//! deterministic nearest-first with a sticky lock until the target dies.
//! Navigation is ported from the latest GoC GhostCore.dll PathFinder (height
//! profile physics simulation) so the bot can move and cast skills together;
//! heightfield contours are grouped into continuous floors so monsters in
//! front on the same ground are always attacked instead of being run past;
//! path cost also prefers landings closer to the target x.  Combat always
//! faces the target before attacking, treats monsters off the heightfield
//! surface as flying for ignore_fly, and faces inward at left/right walls.
//! Heal tab exposes three MP Heal slots (1/2/3).  Combat returns to the
//! working area first, then prefers monsters on the player's own floor.
//! Buff skills are re-applied on every Start and cast one at a time (spaced
//! 0.45s) while Combat yields the casting slot so buff keys are not dropped.
//! Target selection has a single Smart mode: within +/-smart_x_threshold
//! (default 100px) the side with more monsters wins and the character turns
//! to face that side (releasing a lock if the majority side flips).  The
//! position is saved on Start and the bot returns there if it leaves the
//! working area (with a no-progress watchdog so it never freezes outside).
//! The topbar has a packet-capture start/stop button left of Save config
//! with its live capture status shown underneath.

use std::io::{BufRead, BufReader};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::mpsc;
use std::sync::Mutex;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use tauri::{Manager, WebviewUrl, WebviewWindowBuilder, WindowEvent};

struct BackendState {
    child: Mutex<Option<Child>>,
}

impl Drop for BackendState {
    fn drop(&mut self) {
        if let Ok(mut guard) = self.child.lock() {
            if let Some(mut child) = guard.take() {
                let _ = child.kill();
                let _ = child.wait();
            }
        }
    }
}

fn repo_root() -> Option<PathBuf> {
    if let Ok(p) = std::env::var("GOC_ROOT") {
        let pb = PathBuf::from(p);
        if pb.join("app").is_dir() {
            return Some(pb);
        }
    }
    // Development: fe/src-tauri -> fe -> <repo root>
    if let Ok(md) = std::env::var("CARGO_MANIFEST_DIR") {
        let manifest = PathBuf::from(md);
        if let Some(root) = manifest.parent().and_then(|p| p.parent()) {
            if root.join("app").is_dir() {
                return Some(root.to_path_buf());
            }
        }
    }
    // Installed layout: walk up from the executable looking for app/
    if let Ok(exe) = std::env::current_exe() {
        let mut cur = exe.parent().map(|p| p.to_path_buf());
        for _ in 0..8 {
            if let Some(dir) = cur {
                if dir.join("app").is_dir() {
                    return Some(dir);
                }
                cur = dir.parent().map(|p| p.to_path_buf());
            } else {
                break;
            }
        }
    }
    None
}

fn python_candidates() -> Vec<(String, Vec<String>)> {
    let mut out: Vec<(String, Vec<String>)> = Vec::new();
    if let Ok(custom) = std::env::var("GOC_PYTHON") {
        if !custom.trim().is_empty() {
            out.push((custom, vec![]));
        }
    }
    out.push(("python".to_string(), vec![]));
    out.push(("python3".to_string(), vec![]));
    out.push(("py".to_string(), vec!["-3".to_string()]));
    out
}

fn spawn_backend(root: &PathBuf) -> Result<(Child, serde_json::Value), String> {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let token = format!("{:x}{:x}", nanos, std::process::id());
    let mut last_err = String::from("no python interpreter found (set GOC_PYTHON)");

    for (py, pre_args) in python_candidates() {
        let mut cmd = Command::new(&py);
        for arg in &pre_args {
            cmd.arg(arg);
        }
        cmd.arg("-m")
            .arg("app")
            .arg("--host")
            .arg("127.0.0.1")
            .arg("--port")
            .arg("0")
            .arg("--token")
            .arg(&token)
            .arg("--parent-pid")
            .arg(std::process::id().to_string());
        cmd.current_dir(root)
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::inherit());

        match cmd.spawn() {
            Ok(mut child) => {
                let Some(stdout) = child.stdout.take() else {
                    let _ = child.kill();
                    last_err = "backend stdout unavailable".to_string();
                    continue;
                };
                let (tx, rx) = mpsc::channel::<Result<serde_json::Value, String>>();
                std::thread::spawn(move || {
                    let reader = BufReader::new(stdout);
                    for line in reader.lines().map_while(Result::ok) {
                        if let Some(rest) = line.strip_prefix("GOC_BACKEND_READY ") {
                            match serde_json::from_str::<serde_json::Value>(rest) {
                                Ok(value) => {
                                    let _ = tx.send(Ok(value));
                                }
                                Err(e) => {
                                    let _ = tx.send(Err(format!("bad backend info: {e}")));
                                }
                            }
                            return;
                        }
                        if let Some(rest) = line.strip_prefix("GOC_BACKEND_ERROR ") {
                            let _ = tx.send(Err(rest.to_string()));
                            return;
                        }
                    }
                    let _ = tx.send(Err("backend exited before becoming ready".to_string()));
                });

                match rx.recv_timeout(Duration::from_secs(30)) {
                    Ok(Ok(info)) => return Ok((child, info)),
                    Ok(Err(e)) => {
                        let _ = child.kill();
                        let _ = child.wait();
                        last_err = format!("{py}: {e}");
                    }
                    Err(_) => {
                        let _ = child.kill();
                        let _ = child.wait();
                        last_err = format!("{py}: timeout waiting for backend");
                    }
                }
            }
            Err(e) => {
                last_err = format!("{py}: {e}");
            }
        }
    }
    Err(last_err)
}

#[tauri::command]
fn minimize_main_window(app: tauri::AppHandle) {
    // Bot bắt đầu chạy (F10/Start): thu nhỏ FE để lộ cửa sổ game khi đang treo.
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.minimize();
    }
}

#[tauri::command]
fn restore_main_window(app: tauri::AppHandle) {
    // F10/stop auto: hiện lại FE đầy đủ và đưa lên trước.
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.unminimize();
        let _ = window.show();
        let _ = window.set_focus();
    }
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .invoke_handler(tauri::generate_handler![minimize_main_window, restore_main_window])
        .setup(|app| {
            let mut init_script = String::new();
            match repo_root() {
                Some(root) => match spawn_backend(&root) {
                    Ok((child, info)) => {
                        let js = serde_json::to_string(&info)
                            .unwrap_or_else(|_| "null".to_string());
                        init_script.push_str(&format!("window.__GOC_BACKEND__ = {js};"));
                        app.manage(BackendState {
                            child: Mutex::new(Some(child)),
                        });
                    }
                    Err(err) => {
                        let js = serde_json::to_string(&err)
                            .unwrap_or_else(|_| "\"backend error\"".to_string());
                        init_script.push_str(&format!("window.__GOC_BACKEND_ERROR__ = {js};"));
                        app.manage(BackendState {
                            child: Mutex::new(None),
                        });
                    }
                },
                None => {
                    init_script.push_str(
                        "window.__GOC_BACKEND_ERROR__ = \"Không tìm thấy thư mục app/ (đặt GOC_ROOT)\";",
                    );
                    app.manage(BackendState {
                        child: Mutex::new(None),
                    });
                }
            }

            let handle = app.handle().clone();
            WebviewWindowBuilder::new(&handle, "main", WebviewUrl::App("index.html".into()))
                .title("GoC Lite - Ghost Online Client")
                .inner_size(1360.0, 860.0)
                .min_inner_size(1060.0, 690.0)
                .initialization_script(init_script)
                .build()?;
            Ok(())
        })
        .on_window_event(|window, event| {
            if let WindowEvent::Destroyed = event {
                if window.label() == "main" {
                    window.app_handle().exit(0);
                }
            }
        })
        .run(tauri::generate_context!())
        .expect("error while running GoC Lite");
}
