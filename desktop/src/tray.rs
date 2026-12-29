use crate::{dialog, restore, service_url, Action, Paths, Shell, DISPLAY_NAME};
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
    import: MenuItem<Wry>,
    force_quit: MenuItem<Wry>,
    autostart: CheckMenuItem<Wry>,
    hide: CheckMenuItem<Wry>,
}

impl Items {
    pub fn status(&self, label: &str, ready: bool) {
        let _ = self.status.set_text(format!("{DISPLAY_NAME} · {label}"));
        let _ = self.browser.set_enabled(ready);
        let _ = self.updates.set_enabled(ready);
        let _ = self.import.set_enabled(ready);
        let _ = self.force_quit.set_enabled(ready);
    }

    pub fn hide_on_close(&self) -> bool {
        self.hide.is_checked().unwrap_or(true)
    }
}

pub fn build(app: &AppHandle, paths: &Paths) -> tauri::Result<Items> {
    let item = |key: &str, label: &str, active: bool| {
        MenuItem::with_id(app, key, label, active, None::<&str>)
    };
    let status = item("status", &format!("{DISPLAY_NAME} · 启动中"), false)?;
    let show = item("show", "打开主界面", true)?;
    let browser = item("browser", "在浏览器中打开", false)?;
    let updates = item("updates", "检查更新…", false)?;
    let quit = item("quit", "安全退出", true)?;
    let force_quit = item("force-quit", "强制退出…", false)?;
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
    let import = item("import", "导入已有 .data…", false)?;
    let settings = Submenu::with_items(app, "设置", true, &[&hide, &import, &log])?;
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
            &force_quit,
        ],
    )?;
    let tray = TrayIconBuilder::with_id("cloud-nte")
        .icon(Image::from_bytes(include_bytes!("../icons/32x32.png"))?);
    #[cfg(target_os = "linux")]
    let tray = tray.title(DISPLAY_NAME).on_tray_icon_event(|tray, event| {
        // StatusNotifierItem sends Activate on left click and opens the menu on right click.
        use tauri::tray::{MouseButton, TrayIconEvent};
        if let TrayIconEvent::Click {
            button: MouseButton::Left,
            ..
        } = event
        {
            restore(tray.app_handle());
        }
    });
    #[cfg(not(target_os = "linux"))]
    let tray = tray.tooltip(DISPLAY_NAME);
    tray.menu(&menu)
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
        import,
        force_quit,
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
                dialog(app, "无法修改登录启动项，请检查系统权限。").show(|_| {});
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
                dialog(app, "无法保存关闭窗口设置，请检查数据目录权限。").show(|_| {});
            }
        }
        "log" => {
            let _ = open::that_detached(shell.paths.log());
        }
        "import" if shell.port().is_some() => {
            restore(app);
            let handle = app.clone();
            app.dialog()
                .file()
                .set_title(format!("{DISPLAY_NAME} · 选择已退出服务的 .data 目录"))
                .pick_folder(move |selected| {
                    if let Some(path) = selected.and_then(|file| file.into_path().ok()) {
                        crate::ask(
                            &handle,
                            &format!(
                                "从以下目录复制账号、登录状态和排班？\n{}\n\n请先退出旧服务，仅选择自己信任的本机目录。副本验证通过后将恢复原有排班。旧目录和当前桌面数据均会保留。",
                                path.display()
                            ),
                            "复制并切换",
                            Action::Import(path),
                        );
                    }
                });
        }
        "updates" => shell.send(Action::Check),
        "quit" => shell.send(Action::Quit),
        "force-quit" if shell.port().is_some() => crate::confirm_force_quit(app),
        _ => {}
    }
}

#[cfg(all(debug_assertions, feature = "native-smoke"))]
mod smoke;
