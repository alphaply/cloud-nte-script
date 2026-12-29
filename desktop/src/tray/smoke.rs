//! Exercise real platform menu items and a WebView without modifying OS login items.
//! Compiled only into debug builds with the explicitly selected native-smoke feature.
use super::*;
use std::{
    io::{Read, Write},
    net::TcpStream,
    thread,
    time::{Duration, Instant},
};

pub fn start(app: AppHandle, menu: Menu<Wry>) {
    assert!(std::env::args().any(|arg| arg == "--minimized"));
    assert_eq!(std::env::var("CLOUD_NTE_PORT").as_deref(), Ok("0"));
    assert_eq!(
        std::env::var("CLOUD_NTE_SCHEDULER_ENABLED").as_deref(),
        Ok("0")
    );
    assert!(std::env::var_os("CLOUD_NTE_DESKTOP_HOME").is_some());
    thread::spawn(move || {
        let outcome = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| probe(&app, &menu)));
        if outcome.is_ok() {
            println!("native-smoke OK, dispatching safe quit");
        } else {
            eprintln!("native-smoke FAILED");
        }
        dispatch(&app, "quit");
    });
}

fn until(condition: impl Fn() -> bool) {
    let start = Instant::now();
    while !condition() {
        assert!(
            start.elapsed() < Duration::from_secs(90),
            "native smoke timeout"
        );
        thread::sleep(Duration::from_millis(100));
    }
}

fn probe(app: &AppHandle, menu: &Menu<Wry>) {
    until(|| app.get_webview_window("main").is_some());
    let shell = app.state::<Shell>();
    let window = app.get_webview_window("main").unwrap();
    assert!(!window.is_visible().unwrap());
    assert_eq!(window.title().unwrap(), DISPLAY_NAME);
    #[cfg(target_os = "macos")]
    {
        let items = app.menu().unwrap().items().unwrap();
        let app_menu = items.first().unwrap().as_submenu().unwrap();
        assert_eq!(app_menu.text().unwrap(), DISPLAY_NAME);
    }
    assert!(app.tray_by_id("cloud-nte").is_some());
    let keys: Vec<_> = menu
        .items()
        .unwrap()
        .iter()
        .map(|i| i.id().0.clone())
        .collect();
    for expected in [
        "status",
        "show",
        "browser",
        "autostart",
        "updates",
        "quit",
        "force-quit",
    ] {
        assert!(keys.iter().any(|key| key == expected));
    }
    assert!(!shell.tray.browser.is_enabled().unwrap());
    assert!(!shell.tray.force_quit.is_enabled().unwrap());
    until(|| shell.port().is_some() && shell.tray.updates.is_enabled().unwrap());
    until(|| shell.tray.force_quit.is_enabled().unwrap());
    let port = shell.port().unwrap();
    until(|| window.url().is_ok_and(|url| url == service_url(port)));
    assert_eq!(window.title().unwrap(), DISPLAY_NAME);
    assert_eq!(
        shell.tray.status.text().unwrap(),
        format!("{DISPLAY_NAME} · 已就绪")
    );
    println!(
        "menu={keys:?} window={} status={} port={port}",
        window.title().unwrap(),
        shell.tray.status.text().unwrap()
    );
    assert!(shell.tray.browser.is_enabled().unwrap());
    assert!(shell.tray.import.is_enabled().unwrap());
    dispatch(app, "show");
    until(|| window.is_visible().unwrap());
    assert!(shell.tray.hide_on_close());
    window.close().unwrap();
    until(|| !window.is_visible().unwrap());
    let mut sock = TcpStream::connect(("127.0.0.1", port)).unwrap();
    sock.set_read_timeout(Some(Duration::from_secs(4))).unwrap();
    sock.write_all(b"GET /api/v1/health HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
        .unwrap();
    let mut response = String::new();
    sock.read_to_string(&mut response).unwrap();
    assert!(response.starts_with("HTTP/1.1 200"));
    println!(
        "hidden health={}",
        response.split("\r\n\r\n").last().unwrap()
    );
    shell.tray.hide.set_checked(false).unwrap();
    dispatch(app, "hide");
    assert!(shell.paths.close_flag().exists());
    shell.tray.hide.set_checked(true).unwrap();
    dispatch(app, "hide");
    assert!(!shell.paths.close_flag().exists());
}
