#![cfg_attr(target_os = "windows", windows_subsystem = "windows")]

mod runtime;
mod tray;

use runtime::Paths;
use serde::{Deserialize, Serialize};
use std::{
    sync::{
        atomic::{AtomicBool, Ordering},
        mpsc, Mutex,
    },
    thread,
};
use tauri::{
    webview::NewWindowResponse, window::Color, AppHandle, Manager, RunEvent, Url, WebviewUrl,
    WebviewWindow, WebviewWindowBuilder, WindowEvent,
};
use tauri_plugin_dialog::{
    DialogExt, MessageDialogBuilder, MessageDialogButtons, MessageDialogResult,
};

// On Linux Tauri's productName also determines the DEB name and resource directory.
const DISPLAY_NAME: &str = "云异环助手";

#[derive(Clone, Debug)]
enum Action {
    Retry,
    Check,
    Apply,
    Import(std::path::PathBuf),
    Quit,
    WaitQuit,
    ForceQuit,
}

#[derive(Clone, Default, Deserialize, Serialize)]
#[serde(default)]
struct Transfer {
    stage: String,
    file: String,
    source: String,
    index: usize,
    count: usize,
    elapsed: u64,
    retry: bool,
    reason: String,
    received: Option<u64>,
    total: Option<u64>,
    bytes_per_second: Option<u64>,
}

#[derive(Clone, Default, Serialize)]
struct Snapshot {
    percent: u8,
    message: String,
    first_run: bool,
    phase: &'static str,
    failed: bool,
    log: Vec<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    transfer: Option<Transfer>,
    #[serde(skip)]
    port: Option<u16>,
}

#[derive(Deserialize)]
struct Event {
    event: String,
    #[serde(default)]
    message: String,
    #[serde(default)]
    percent: u8,
    #[serde(default)]
    imported: bool,
    port: Option<u16>,
    transfer: Option<Transfer>,
}

impl Snapshot {
    fn begin(&mut self, phase: &'static str) {
        // A manual update after ready or an explicit retry starts a new run.
        // Automatic updates and their dependency sync share startup's high-water mark.
        if self.phase == "ready" || self.failed {
            self.percent = 0;
            self.log.clear();
        }
        self.phase = phase;
        self.transfer = None;
    }

    fn record(&mut self, percent: u8, message: &str, transfer: Option<Transfer>) {
        self.failed = false;
        self.percent = self.percent.max(percent.min(100));
        self.message = message.to_owned();
        let mut line = self.message.clone();
        if let Some(t) = &transfer {
            if !t.file.is_empty() {
                line.push_str(&format!(" · {}", t.file));
            }
            if t.retry {
                if !t.reason.is_empty() {
                    line.push_str(&format!(" · {}", t.reason));
                }
                line.push_str(" · 换源重试");
            }
            line.push_str(&format!(" · {}", t.source));
            if t.count > 0 {
                line.push_str(&format!(" {}/{}", t.index, t.count));
            } else if t.index > 0 {
                line.push_str(&format!(" {}", t.index));
            }
        }
        self.transfer = transfer;
        // Byte samples and one-second heartbeats do not evict earlier steps.
        if self.log.last() != Some(&line) {
            if self.log.len() >= 64 {
                self.log.remove(0);
            }
            self.log.push(line);
        }
    }
}

struct Shell {
    state: Mutex<Snapshot>,
    paths: Paths,
    actions: mpsc::Sender<Action>,
    tray: tray::Items,
    exiting: AtomicBool,
}

impl Shell {
    fn send(&self, action: Action) {
        let _ = self.actions.send(action);
    }

    fn port(&self) -> Option<u16> {
        self.state.lock().unwrap().port
    }
}

fn quiet(args: impl IntoIterator<Item = String>) -> bool {
    args.into_iter()
        .any(|arg| arg == "--minimized" || arg == "--autostart")
}

fn bootstrap_url() -> Url {
    if cfg!(windows) {
        "http://tauri.localhost/"
    } else {
        "tauri://localhost/"
    }
    .parse()
    .unwrap()
}

fn local_page(url: &Url) -> bool {
    let home = bootstrap_url();
    url.scheme() == home.scheme()
        && url.host_str() == home.host_str()
        && url.port().is_none()
        && url.username().is_empty()
        && url.password().is_none()
}

fn service_page(url: &Url, port: Option<u16>) -> bool {
    url.scheme() == "http"
        && url.host_str() == Some("127.0.0.1")
        && port.is_some()
        && url.port_or_known_default() == port
        && url.username().is_empty()
        && url.password().is_none()
}

fn service_url(port: u16) -> Url {
    format!("http://127.0.0.1:{port}/").parse().unwrap()
}

fn require_launcher(window: &WebviewWindow) -> Result<(), String> {
    if window.label() == "main" && window.url().is_ok_and(|url| local_page(&url)) {
        Ok(())
    } else {
        Err("该操作仅限本地启动页".into())
    }
}

#[tauri::command]
fn startup_status(
    window: WebviewWindow,
    shell: tauri::State<'_, Shell>,
) -> Result<Snapshot, String> {
    require_launcher(&window)?;
    Ok(shell.state.lock().unwrap().clone())
}

#[tauri::command]
fn retry_startup(window: WebviewWindow, shell: tauri::State<'_, Shell>) -> Result<(), String> {
    require_launcher(&window)?;
    if shell.state.lock().unwrap().failed {
        shell.send(Action::Retry);
    }
    Ok(())
}

#[tauri::command]
fn show_log(window: WebviewWindow, shell: tauri::State<'_, Shell>) -> Result<(), String> {
    require_launcher(&window)?;
    open::that_detached(shell.paths.log()).map_err(|_| "暂时无法打开日志".into())
}

fn restore(app: &AppHandle) {
    #[cfg(target_os = "macos")]
    let _ = app.set_dock_visibility(true);
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.show();
        let _ = window.unminimize();
        let _ = window.set_focus();
    }
}

fn hide(window: &tauri::Window) {
    if window.hide().is_ok() {
        #[cfg(target_os = "macos")]
        let _ = window.app_handle().set_dock_visibility(false);
    }
}

fn shutdown(app: &AppHandle) {
    app.state::<Shell>().exiting.store(true, Ordering::Release);
    app.exit(0);
}

fn show_progress(app: &AppHandle, percent: u8, message: &str) {
    app.state::<Shell>()
        .state
        .lock()
        .unwrap()
        .record(percent, message, None);
}

fn splash(app: &AppHandle) {
    let shell = app.state::<Shell>();
    shell.state.lock().unwrap().port = None;
    if let Some(window) = app.get_webview_window("main") {
        if !window.url().is_ok_and(|url| local_page(&url)) {
            let _ = window.navigate(bootstrap_url());
        }
    }
}

fn show_failure(app: &AppHandle, message: &str) {
    show_progress(app, 0, message);
    let shell = app.state::<Shell>();
    shell.state.lock().unwrap().failed = true;
    shell.tray.status("启动失败 · 点击主界面重试", false);
    splash(app);
}

fn dialog(app: &AppHandle, message: impl Into<String>) -> MessageDialogBuilder<tauri::Wry> {
    app.dialog().message(message).title(DISPLAY_NAME)
}

fn ask(app: &AppHandle, message: &str, ok: &str, action: Action) {
    let handle = app.clone();
    dialog(app, message)
        .buttons(MessageDialogButtons::OkCancelCustom(
            ok.into(),
            "取消".into(),
        ))
        .show(move |yes| {
            if yes {
                handle.state::<Shell>().send(action);
            }
        });
}

fn confirm_force_quit(app: &AppHandle) {
    ask(
        app,
        "强制退出将取消所有排队任务，立即中断执行进程和诊断台。未保存的进度可能丢失，已提交的游戏操作无法撤销。确定退出吗？",
        "强制退出",
        Action::ForceQuit,
    );
}

fn choose_quit(app: &AppHandle, message: String) {
    let handle = app.clone();
    dialog(app, message)
        .buttons(MessageDialogButtons::YesNoCancelCustom(
            "空闲后退出".into(),
            "强制退出…".into(),
            "取消".into(),
        ))
        .show_with_result(move |choice| {
            if choice == MessageDialogResult::Yes
                || choice == MessageDialogResult::Custom("空闲后退出".into())
            {
                handle.state::<Shell>().send(Action::WaitQuit);
            } else if choice == MessageDialogResult::No
                || choice == MessageDialogResult::Custom("强制退出…".into())
            {
                confirm_force_quit(&handle);
            }
        });
}

fn handle_event(app: &AppHandle, event: Event) {
    let shell = app.state::<Shell>();
    match event.event.as_str() {
        "progress" => {
            shell
                .state
                .lock()
                .unwrap()
                .record(event.percent, &event.message, event.transfer)
        }
        "ready" => {
            let Some(port) = event.port.filter(|p| *p > 0) else {
                return;
            };
            {
                let mut state = shell.state.lock().unwrap();
                state.port = Some(port);
                state.phase = "ready";
            }
            show_progress(app, 100, &event.message);
            let label = if event.imported {
                "已就绪 · 已导入本地副本"
            } else {
                "已就绪"
            };
            shell.tray.status(label, true);
            if let Some(window) = app.get_webview_window("main") {
                if let Err(err) = window.navigate(service_url(port)) {
                    show_failure(app, &format!("打开本地服务失败 · {err}"));
                }
            }
        }
        "busy" => shell.tray.status("任务运行中", true),
        "idle" => shell.tray.status("已就绪", true),
        "checking" => shell.tray.status("正在检查更新", true),
        "waiting_update" => shell.tray.status("任务结束后更新", true),
        "waiting_quit" => shell.tray.status("任务结束后退出", true),
        "updating" | "closing" | "importing" => {
            let (phase, label) = match event.event.as_str() {
                "closing" => ("closing", "正在安全退出"),
                "importing" => ("importing", "正在导入本地数据"),
                _ => ("updating", "更新中"),
            };
            {
                let mut state = shell.state.lock().unwrap();
                state.begin(phase);
                state.record(event.percent.max(15), &event.message, event.transfer);
            }
            shell.tray.status(label, false);
            splash(app);
        }
        "prepared" => {
            shell.state.lock().unwrap().begin("starting");
            shell.tray.status("启动中", false)
        }
        "available" => ask(app, &event.message, "空闲后更新", Action::Apply),
        "confirm_quit" => choose_quit(app, event.message),
        "shell" => {
            dialog(
                app,
                format!(
                    "桌面壳 v{} 已发布，是否查看新安装包？用户数据将继续保留。",
                    event.message
                ),
            )
            .buttons(MessageDialogButtons::OkCancelCustom(
                "查看下载".into(),
                "暂不更新".into(),
            ))
            .show(|yes| {
                if yes {
                    let _ = open::that_detached(
                        "https://github.com/alphaply/cloud-nte-script/releases/latest",
                    );
                }
            });
        }
        "problem" | "info" => {
            if app
                .get_webview_window("main")
                .is_some_and(|w| w.is_visible().unwrap_or(false))
            {
                dialog(app, event.message).show(|_| {});
            } else {
                shell.tray.status(&event.message, shell.port().is_some());
            }
        }
        _ => {}
    }
}

fn setup(app: &mut tauri::App) -> Result<(), Box<dyn std::error::Error>> {
    // An unbundled macOS debug executable has no .app resource directory.
    let paths = Paths::resolve(app.path().resource_dir().ok())?;
    let (actions, receiver) = mpsc::channel();
    let tray = tray::build(app.handle(), &paths)?;
    app.manage(Shell {
        paths: paths.clone(),
        actions,
        tray,
        state: Mutex::new(Snapshot {
            first_run: paths.first_run(),
            phase: "starting",
            ..Snapshot::default()
        }),
        exiting: AtomicBool::new(false),
    });
    let silent = quiet(std::env::args().skip(1));
    let navigation = app.handle().clone();
    let links = navigation.clone();
    WebviewWindowBuilder::new(app, "main", WebviewUrl::App("index.html".into()))
        .title(DISPLAY_NAME)
        .inner_size(1190., 800.)
        .min_inner_size(760., 520.)
        .center()
        .visible(!silent)
        .focused(!silent)
        .background_color(Color(14, 32, 51, 255))
        .on_navigation(move |url| {
            local_page(url) || service_page(url, navigation.state::<Shell>().port())
        })
        .on_new_window(move |url, _| {
            if (url.scheme() == "https"
                && url.host_str().is_some()
                && url.username().is_empty()
                && url.password().is_none())
                || service_page(&url, links.state::<Shell>().port())
            {
                let _ = open::that_detached(url.as_str());
            }
            NewWindowResponse::Deny
        })
        .build()?;
    #[cfg(target_os = "macos")]
    if silent {
        app.set_dock_visibility(false);
    }
    let handle = app.handle().clone();
    thread::spawn(move || runtime::supervise(handle, paths, receiver));
    Ok(())
}

fn main() {
    #[cfg(target_os = "linux")]
    glib::set_application_name(DISPLAY_NAME);

    let app = tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, args, _cwd| {
            if !quiet(args) {
                restore(app);
            }
        }))
        .plugin(
            tauri_plugin_autostart::Builder::new()
                .app_name(DISPLAY_NAME)
                .args(["--autostart", "--minimized"])
                .build(),
        )
        .plugin(tauri_plugin_dialog::init())
        .invoke_handler(tauri::generate_handler![
            startup_status,
            retry_startup,
            show_log
        ])
        .setup(setup)
        .on_window_event(|window, event| {
            if let WindowEvent::CloseRequested { api, .. } = event {
                api.prevent_close();
                let shell = window.state::<Shell>();
                if shell.tray.hide_on_close() {
                    hide(window);
                } else {
                    shell.send(Action::Quit);
                }
            }
        })
        .build(tauri::generate_context!())
        .expect("云异环助手桌面组件初始化失败");
    app.run(|app, event| match event {
        RunEvent::ExitRequested { api, .. } => {
            let shell = app.state::<Shell>();
            if !shell.exiting.load(Ordering::Acquire) {
                api.prevent_exit();
                shell.send(Action::Quit);
            }
        }
        #[cfg(target_os = "macos")]
        RunEvent::Reopen { .. } => restore(app),
        _ => {}
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn legacy_progress_clears_the_transfer_without_rewinding() {
        let mut state = Snapshot::default();
        let download: Event = serde_json::from_str(
            r#"{"event":"progress","percent":51,"message":"正在下载","transfer":{"stage":"release","index":1,"count":5,"source":"加速源","received":14200000,"total":32800000,"bytes_per_second":2400000}}"#,
        ).unwrap();
        state.record(download.percent, &download.message, download.transfer);
        let snapshot = serde_json::to_value(&state).unwrap();
        assert_eq!(snapshot["transfer"]["bytes_per_second"], 2_400_000);
        assert_eq!(snapshot["transfer"]["received"], 14_200_000);
        let old: Event =
            serde_json::from_str(r#"{"event":"progress","percent":26,"message":"正在校验依赖"}"#)
                .unwrap();
        state.record(old.percent, &old.message, old.transfer);
        assert_eq!(state.percent, 51);
        assert!(serde_json::to_value(&state)
            .unwrap()
            .get("transfer")
            .is_none());
        assert_eq!(state.log.len(), 2);
    }

    #[test]
    fn heartbeat_keeps_one_record_per_source_and_resets_only_for_new_runs() {
        let mut state = Snapshot::default();
        state.begin("starting");
        for index in 1..=2 {
            for elapsed in 0..=100 {
                state.record(
                    25,
                    "正在安装依赖",
                    Some(Transfer {
                        stage: "dependencies".into(),
                        source: "镜像".into(),
                        index,
                        count: 2,
                        retry: index > 1,
                        elapsed,
                        ..Transfer::default()
                    }),
                );
            }
        }
        assert_eq!(state.log.len(), 2);
        assert!(state.log[1].contains("换源重试 · 镜像 2/2"));
        assert_eq!(state.transfer.as_ref().unwrap().elapsed, 100);
        assert_eq!(state.transfer.as_ref().unwrap().received, None);
        state.begin("updating");
        state.record(15, "检查更新", None);
        assert_eq!(state.percent, 25);
        state.phase = "ready";
        state.record(100, "已就绪", None);
        state.begin("updating");
        state.record(15, "手动更新", None);
        assert_eq!(state.percent, 15);
        assert_eq!(state.log, ["手动更新"]);
        state.failed = true;
        state.begin("starting");
        state.record(4, "重试", None);
        assert_eq!(state.percent, 4);
    }

    #[test]
    fn native_display_name_matches_the_product_name() {
        let config: serde_json::Value =
            serde_json::from_str(include_str!("../tauri.conf.json")).unwrap();
        assert_eq!(config["productName"], DISPLAY_NAME);
    }

    #[test]
    fn silent_flags_are_explicit() {
        assert!(quiet(["--autostart".into()]));
        assert!(quiet(["--minimized".into()]));
        assert!(!quiet(["--no-update".into()]));
    }

    #[test]
    fn local_commands_and_backend_urls_have_distinct_trust_boundaries() {
        let url = service_url(18888);
        assert!(service_page(&url, Some(18888)));
        assert!(!service_page(&url, Some(8765)));
        assert!(!service_page(&url, None));
        assert!(!local_page(&url));
        assert!(local_page(&bootstrap_url()));
        for value in [
            "https://example.org/",
            "http://127.0.0.1.evil.invalid:18888/",
            "http://user@127.0.0.1:18888/",
            "file:///tmp/test",
            "javascript:alert(1)",
        ] {
            let candidate = Url::parse(value).unwrap();
            assert!(!service_page(&candidate, Some(18888)));
            assert!(!local_page(&candidate));
        }
    }
}
