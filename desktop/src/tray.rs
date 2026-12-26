use crate::{restore, service_url, Action, Paths, Shell};
use std::fs;
use tauri::{
    image::Image,
    menu::{CheckMenuItem, Menu, MenuItem, PredefinedMenuItem, Submenu},
    tray::TrayIconBuilder,
    AppHandle, Manager, Wry,
};
use tauri_plugin_autostart::ManagerExt;
use tauri_plugin_dialog::DialogExt;

pub struct Items {
    status: MenuItem<Wry>,
    browser: MenuItem<Wry>,
    updates: MenuItem<Wry>,
    autostart: CheckMenuItem<Wry>,
    hide: CheckMenuItem<Wry>,
}

impl Items {
    pub fn status(&self, label: &str, ready: bool) {
        let _ = self.status.set_text(format!("Cloud NTE · {label}"));
        let _ = self.browser.set_enabled(ready);
        let _ = self.updates.set_enabled(ready);
    }

    pub fn hide_on_close(&self) -> bool {
        self.hide.is_checked().unwrap_or(true)
    }
}

pub fn build(app: &AppHandle, paths: &Paths) -> tauri::Result<Items> {
    let item = |key: &str, label: &str, active: bool| {
        MenuItem::with_id(app, key, label, active, None::<&str>)
    };
    let status = item("status", "Cloud NTE · 启动中", false)?;
    let show = item("show", "打开主界面", true)?;
    let browser = item("browser", "在浏览器中打开", false)?;
    let updates = item("updates", "检查更新…", false)?;
    let quit = item("quit", "安全退出", true)?;
    let autostart = CheckMenuItem::with_id(
        app,
        "autostart",
        "登录时静默启动",
        true,
        app.autolaunch().is_enabled().unwrap_or(false),
        None::<&str>,
    )?;
    let hide = CheckMenuItem::with_id(
        app,
        "hide",
        "关闭窗口时隐藏到托盘",
        true,
        !paths.close_flag().exists(),
        None::<&str>,
    )?;
    let log = item("log", "查看启动日志", true)?;
    let settings = Submenu::with_items(app, "设置", true, &[&hide, &log])?;
    let menu = Menu::with_items(
        app,
        &[
            &status,
            &PredefinedMenuItem::separator(app)?,
            &show,
            &browser,
            &autostart,
            &settings,
            &updates,
            &PredefinedMenuItem::separator(app)?,
            &quit,
        ],
    )?;
    TrayIconBuilder::with_id("cloud-nte")
        .icon(Image::from_bytes(include_bytes!("../icons/32x32.png"))?)
        .tooltip("Cloud NTE")
        .menu(&menu)
        .show_menu_on_left_click(true)
        .on_menu_event(|app, event| dispatch(app, event.id.as_ref()))
        .build(app)?;
    #[cfg(all(debug_assertions, feature = "native-smoke"))]
    if std::env::args().any(|arg| arg == "--smoke-test") {
        smoke::start(app.clone(), menu);
    }
    Ok(Items {
        status,
        browser,
        updates,
        autostart,
        hide,
    })
}

fn dispatch(app: &AppHandle, id: &str) {
    let shell = app.state::<Shell>();
    match id {
        "show" => restore(app),
        "browser" => {
            if let Some(port) = shell.port() {
                let _ = open::that_detached(service_url(port).as_str());
            }
        }
        "autostart" => {
            let manager = app.autolaunch();
            let change = if shell.tray.autostart.is_checked().unwrap_or(false) {
                manager.enable()
            } else {
                manager.disable()
            };
            if change.is_err() {
                app.dialog()
                    .message("无法修改登录启动项，请检查系统权限。")
                    .show(|_| {});
            }
            let _ = shell
                .tray
                .autostart
                .set_checked(manager.is_enabled().unwrap_or(false));
        }
        "hide" => {
            let flag = shell.paths.close_flag();
            let change = if shell.tray.hide_on_close() {
                fs::remove_file(&flag)
            } else {
                fs::write(&flag, b"1")
            };
            if change.is_err() {
                let _ = shell.tray.hide.set_checked(!flag.exists());
                app.dialog()
                    .message("无法保存关闭窗口设置，请检查数据目录权限。")
                    .show(|_| {});
            }
        }
        "log" => {
            let _ = open::that_detached(shell.paths.log());
        }
        "updates" => shell.send(Action::Check),
        "quit" => shell.send(Action::Quit),
        _ => {}
    }
}

#[cfg(all(debug_assertions, feature = "native-smoke"))]
mod smoke;
