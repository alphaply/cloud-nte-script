mod directories;

use directories::{directories, overlap, setting, USER_FOLDER};
use process_wrap::std::{ChildWrapper, CommandWrap, KillOnDrop};
use std::{
    env, fs,
    io::{self, BufRead, BufReader, Write},
    path::{Path, PathBuf},
    process::{Command, Stdio},
    sync::mpsc::{self, Receiver},
    thread,
    time::{Duration, Instant},
};
use tauri::{AppHandle, Manager};

use crate::{handle_event, show_failure, show_progress, shutdown, Action, Event, Shell, Transfer};

// Use direct CPython mirrors first. GitHub proxies still require connectivity to a relay.
const PYTHON_MIRRORS: [(&str, &str); 5] = [
    ("npmmirror", "https://registry.npmmirror.com/-/binary/python-build-standalone"),
    ("中科大", "https://mirrors.ustc.edu.cn/github-release/astral-sh/python-build-standalone"),
    ("南京大学", "https://mirror.nju.edu.cn/github-release/astral-sh/python-build-standalone"),
    ("GitHub 加速", "https://gh-proxy.org/https://github.com/astral-sh/python-build-standalone/releases/download"),
    ("GitHub", "https://github.com/astral-sh/python-build-standalone/releases/download"),
];

#[derive(Clone, Debug)]
pub struct Paths {
    pub data: PathBuf,
    work: PathBuf,
    assets: PathBuf,
    engine: PathBuf,
    source: Option<PathBuf>,
    no_update: bool,
}

impl Paths {
    pub fn resolve(resources: Option<PathBuf>) -> io::Result<Self> {
        let default = dirs::data_local_dir().ok_or_else(|| io::Error::other("无法定位用户目录"))?;
        let home = setting("CLOUD_NTE_DESKTOP_HOME").unwrap_or_else(|| default.join(USER_FOLDER));
        let dev = cfg!(debug_assertions) && !env::args().any(|arg| arg == "--packaged");
        let repo = Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap();
        let source =
            dev.then(|| setting("CLOUD_NTE_DESKTOP_SOURCE").unwrap_or_else(|| repo.to_path_buf()));
        let engine = if dev {
            Path::new(env!("CARGO_MANIFEST_DIR")).join("resources")
        } else {
            resources
                .ok_or_else(|| io::Error::other("无法定位桌面安装包资源"))?
                .join("engine")
        };
        let dev_assets = source
            .as_ref()
            .map(|p| p.join(".runtime"))
            .filter(|p| p.join("manifest.json").is_file());
        let (data, work, assets) = directories(&home, dev_assets);
        Ok(Self {
            data,
            work,
            assets,
            engine,
            source,
            no_update: dev || env::args().any(|arg| arg == "--no-update"),
        })
    }

    pub fn log(&self) -> PathBuf {
        self.data.join("logs/desktop.log")
    }

    pub fn close_flag(&self) -> PathBuf {
        self.data.join(".quit-on-close")
    }

    pub fn first_run(&self) -> bool {
        !self.work.join("self-check").is_file()
    }

    fn init(&self) -> io::Result<fs::File> {
        for path in [&self.work, &self.data, &self.assets, &self.engine] {
            if !path.is_absolute() {
                return Err(io::Error::other(format!(
                    "请将「{}」改为完整的绝对路径。",
                    path.display()
                )));
            }
        }
        for (path, label, key) in [
            (&self.work, "运行环境", "CLOUD_NTE_DESKTOP_RUNTIME"),
            (&self.assets, "浏览器缓存", "CLOUD_NTE_RUNTIME_DIR"),
        ] {
            if overlap(&self.data, path) {
                return Err(io::Error::other(format!(
                    "账号数据目录「{}」和{label}目录「{}」相同或互相包含。请取消设置 {key}，或把它改到账号数据目录之外，再重新打开云异环助手。",
                    self.data.display(), path.display()
                )));
            }
        }
        if self.source.is_none() && overlap(&self.work.join("app"), &self.assets) {
            return Err(io::Error::other(format!(
                "程序目录「{}」和浏览器缓存目录「{}」不能重叠。请取消设置 CLOUD_NTE_RUNTIME_DIR，再重新打开云异环助手。",
                self.work.join("app").display(), self.assets.display()
            )));
        }
        let mut builder = fs::DirBuilder::new();
        builder.recursive(true);
        #[cfg(unix)]
        std::os::unix::fs::DirBuilderExt::mode(&mut builder, 0o700);
        builder.create(&self.work)?;
        builder.create(self.data.join("logs"))?;
        let lock = fs::OpenOptions::new()
            .create(true)
            .truncate(false)
            .read(true)
            .write(true)
            .open(self.work.join(".desktop.lock"))?;
        lock.try_lock()
            .map_err(|_| io::Error::other("此运行目录已由其他桌面实例使用"))?;
        if self
            .log()
            .metadata()
            .is_ok_and(|m| m.len() > 2 * 1024 * 1024)
        {
            let _ = fs::rename(self.log(), self.log().with_extension("previous.log"));
        }
        Ok(lock)
    }

    fn uv(&self) -> PathBuf {
        self.engine
            .join("dist")
            .join(if cfg!(windows) { "uv.exe" } else { "uv" })
    }

    fn command(&self, exe: &Path) -> io::Result<Command> {
        let mut cmd = Command::new(exe);
        let log = fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(self.log())?;
        cmd.current_dir(&self.work)
            .env("CLOUD_NTE_DESKTOP_RUNTIME", &self.work)
            .env("CLOUD_NTE_DESKTOP_UV", self.uv())
            .env("CLOUD_NTE_DESKTOP_VERSION", env!("CARGO_PKG_VERSION"))
            .env("CLOUD_NTE_DATA_DIR", &self.data)
            .env("CLOUD_NTE_RUNTIME_DIR", &self.assets)
            .env(
                "CLOUD_NTE_RUNTIME",
                if self.source.is_some() { "git" } else { "zip" },
            )
            .env("UV_PYTHON_INSTALL_DIR", self.work.join("python"))
            .env("UV_CACHE_DIR", self.work.join("uv-cache"))
            .env("UV_NO_CONFIG", "1")
            .env("UV_MANAGED_PYTHON", "1")
            .env("UV_HTTP_RETRIES", "1")
            .env("UV_HTTP_TIMEOUT", "40")
            .env("UV_NO_PROGRESS", "1")
            .env("PYTHONDONTWRITEBYTECODE", "1")
            .env("PYTHONUTF8", "1")
            .env_remove("CLOUD_NTE_APP_VERSION")
            .env_remove("CLOUD_NTE_BUILD_SHA")
            .env_remove("CLOUD_NTE_UPDATED_REEXEC")
            .env_remove("CLOUD_NTE_DESKTOP_SOURCE")
            .env_remove("CLOUD_NTE_DESKTOP_REPAIR")
            .env_remove("CLOUD_NTE_DESKTOP_IMPORT_HOME")
            .env_remove("CLOUD_NTE_DESKTOP_IMPORT_SOURCE")
            .env_remove("CLOUD_NTE_DESKTOP_PENDING")
            .env_remove("PYTHONHOME")
            .env_remove("PYTHONPATH")
            .env_remove("VIRTUAL_ENV")
            .env_remove("UV_PROJECT_ENVIRONMENT")
            .env_remove("UV_LINK_MODE")
            .env_remove("UV_PYTHON")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(log);
        if self.no_update {
            cmd.env("CLOUD_NTE_AUTO_UPDATE", "0");
        }
        if let Some(source) = &self.source {
            cmd.env("CLOUD_NTE_DESKTOP_SOURCE", source);
        }
        Ok(cmd)
    }

    fn launcher(&self, repair: bool) -> io::Result<Command> {
        let mut command = if let Some(source) = &self.source {
            let python = if cfg!(windows) {
                ".venv/Scripts/python.exe"
            } else {
                ".venv/bin/python"
            };
            self.command(&source.join(python))?
        } else {
            let mut uv = self.command(&self.uv())?;
            uv.args([
                "run",
                "--no-project",
                "--python",
                "3.12",
                "--managed-python",
                "--no-python-downloads",
                "python",
            ]);
            uv
        };
        if env::var_os("CLOUD_NTE_DATA_DIR").is_none_or(|p| p.is_empty()) {
            if let Some(home) = self.data.parent() {
                command.env("CLOUD_NTE_DESKTOP_IMPORT_HOME", home);
            }
        }
        if let Some(source) = import_source(env::args_os())? {
            command.env("CLOUD_NTE_DESKTOP_IMPORT_SOURCE", source);
        }
        if repair {
            command.env("CLOUD_NTE_DESKTOP_REPAIR", "1");
        }
        command
            .args(["-I", "-B", "-u", "-X", "utf8"])
            .arg(self.engine.join("launcher.py"));
        Ok(command)
    }
}

fn import_source(
    mut args: impl Iterator<Item = std::ffi::OsString>,
) -> io::Result<Option<PathBuf>> {
    if !args.any(|arg| arg == "--import-data") {
        return Ok(None);
    }
    args.next()
        .map(PathBuf::from)
        .filter(|p| p.is_absolute())
        .map(Some)
        .ok_or_else(|| io::Error::other("请为 --import-data 指定 .data 的绝对路径"))
}

fn spawn(command: Command) -> io::Result<Box<dyn ChildWrapper>> {
    let mut group = CommandWrap::from(command);
    #[cfg(unix)]
    group.wrap(process_wrap::std::ProcessGroup::leader());
    #[cfg(windows)]
    group
        .wrap(process_wrap::std::CreationFlags(0x08000000))
        .wrap(process_wrap::std::JobObject);
    group.wrap(KillOnDrop).spawn()
}

fn python_install(paths: &Paths, mirror: Option<&str>) -> io::Result<Command> {
    let mut cmd = paths.command(&paths.uv())?;
    cmd.args(["python", "install", "3.12", "--no-bin", "--no-registry"])
        .env_remove("UV_PYTHON_INSTALL_MIRROR")
        .env("UV_HTTP_RETRIES", "0")
        .env("UV_HTTP_TIMEOUT", "15")
        .stdin(Stdio::null())
        .stdout(Stdio::null());
    if let Some(base) = mirror {
        cmd.arg("--mirror").arg(base);
    }
    Ok(cmd)
}

fn python(app: &AppHandle, paths: &Paths, actions: &Receiver<Action>) -> io::Result<bool> {
    if paths.source.is_some() {
        return Ok(true);
    }
    let custom = env::var("UV_PYTHON_INSTALL_MIRROR")
        .ok()
        .filter(|url| !url.is_empty());
    let sources = custom
        .as_deref()
        .map(|url| ("自定义镜像", Some(url)))
        .into_iter()
        .chain(PYTHON_MIRRORS.map(|(name, url)| (name, Some(url))))
        .chain([("uv 默认源", None)]);
    let total = PYTHON_MIRRORS.len() + 1 + usize::from(custom.is_some());
    for (index, (label, mirror)) in sources.enumerate() {
        let heartbeat = |elapsed| {
            app.state::<Shell>().state.lock().unwrap().record(
                10,
                "正在准备便携 Python 3.12",
                Some(Transfer {
                    stage: "python".into(),
                    source: label.into(),
                    index: index + 1,
                    count: total,
                    retry: index > 0,
                    elapsed,
                    ..Transfer::default()
                }),
            );
        };
        heartbeat(0);
        let mut child = spawn(python_install(paths, mirror)?)?;
        let started = Instant::now();
        let mut last_update = 0;
        loop {
            if let Some(status) = child.try_wait()? {
                if status.success() {
                    return Ok(true);
                }
                break;
            }
            let elapsed = started.elapsed().as_secs();
            if elapsed >= 90 {
                child.kill()?;
                break;
            }
            if elapsed > last_update {
                heartbeat(elapsed);
                last_update = elapsed;
            }
            if let Ok(Action::Quit) = actions.recv_timeout(Duration::from_millis(120)) {
                child.kill()?;
                return Ok(false);
            }
        }
    }
    Err(io::Error::other("所有 Python 下载源均未成功，请检查网络或设置 UV_PYTHON_INSTALL_MIRROR 后重试。详情见启动日志。"))
}

fn launch(
    app: &AppHandle,
    paths: &Paths,
    actions: &Receiver<Action>,
    repair: bool,
) -> io::Result<()> {
    let _lock = paths.init()?;
    if !python(app, paths, actions)? {
        return Ok(());
    }
    let mut child = spawn(paths.launcher(repair)?)?;
    let mut input = child
        .stdin()
        .take()
        .ok_or_else(|| io::Error::other("无法创建控制管道"))?;
    let output = child
        .stdout()
        .take()
        .ok_or_else(|| io::Error::other("无法读取启动状态"))?;
    let (send, events) = mpsc::channel();
    thread::spawn(move || {
        for line in BufReader::new(output).lines().map_while(Result::ok) {
            if let Some(raw) = line.strip_prefix("@cloud-nte ") {
                if let Ok(event) = serde_json::from_str::<Event>(raw) {
                    if send.send(event).is_err() {
                        break;
                    }
                }
            }
        }
    });
    let mut online = false;
    let mut updating = false;
    let mut quit_after_update = false;
    let mut closing = false;
    let mut timeout = None;
    let mut force_deadline = None;
    let mut failure = None;
    loop {
        for event in events.try_iter() {
            match event.event.as_str() {
                "ready" if event.port.is_some_and(|port| port > 0) => {
                    online = true;
                    updating = false;
                    if quit_after_update {
                        writeln!(input, "quit")?;
                    }
                }
                "closing" => {
                    closing = true;
                    timeout = Some(Instant::now() + Duration::from_secs(45));
                }
                "confirm_quit" | "waiting_quit" => timeout = None,
                "updating" | "importing" => {
                    online = false;
                    updating = true;
                    timeout = None;
                }
                "prepared" => {
                    updating = false;
                    if quit_after_update {
                        child.kill()?;
                        return Ok(());
                    }
                }
                "failed" => failure = Some(event.message.clone()),
                _ => {}
            }
            handle_event(app, event);
        }
        if let Some(status) = child.try_wait()? {
            if force_deadline.is_some() || ((closing || quit_after_update) && status.success()) {
                return Ok(());
            }
            return Err(io::Error::other(failure.unwrap_or_else(|| {
                format!("本地服务意外退出（{status}），请查看日志后重试。")
            })));
        }
        if force_deadline
            .or(timeout)
            .is_some_and(|deadline| Instant::now() >= deadline)
        {
            // No response from the managed tree after the graceful shutdown window.
            child.kill()?;
            return Ok(());
        }
        if let Ok(action) = actions.recv_timeout(Duration::from_millis(120)) {
            if force_deadline.is_some() {
                continue;
            }
            match action {
                Action::ForceQuit if online && !updating => {
                    // Keep a one-shot recovery request even if Python cannot service its pipe.
                    // A late "waiting_quit" or "closing" event must never extend this deadline.
                    fs::write(paths.data.join(".force-quit"), b"1")?;
                    force_deadline = Some(Instant::now() + Duration::from_secs(10));
                    if writeln!(input, "quit-now").is_err() {
                        child.kill()?;
                        return Ok(());
                    }
                }
                Action::Quit if updating => quit_after_update = true,
                Action::Quit if !online => {
                    child.kill()?;
                    return Ok(());
                }
                Action::Quit if !closing => {
                    writeln!(input, "quit")?;
                    timeout = Some(Instant::now() + Duration::from_secs(45));
                }
                Action::WaitQuit if online => writeln!(input, "quit-idle")?,
                Action::Check if online => writeln!(input, "check")?,
                Action::Apply if online => writeln!(input, "apply")?,
                Action::Import(path) if online && !closing => {
                    writeln!(input, "import {}", serde_json::to_string(&path)?)?
                }
                _ => {}
            }
        }
    }
}

pub fn supervise(app: AppHandle, paths: Paths, actions: Receiver<Action>) {
    let mut repair = false;
    loop {
        let shell = app.state::<crate::Shell>();
        shell.state.lock().unwrap().begin("starting");
        shell.tray.status("启动中", false);
        show_progress(&app, 4, "正在检查本地环境");
        match launch(&app, &paths, &actions, repair) {
            Ok(()) => break,
            Err(error) => show_failure(&app, &error.to_string()),
        }
        loop {
            match actions.recv() {
                Ok(Action::Retry) => {
                    repair = true;
                    break;
                }
                Ok(Action::Quit) | Err(_) => return shutdown(&app),
                _ => {}
            }
        }
    }
    shutdown(&app);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn imports_only_explicit_absolute_paths_and_escapes_pipe_frames() {
        let path = env::temp_dir().join("旧数据 目录").join(".data");
        let args = ["--import-data".into(), path.clone().into_os_string()];
        assert_eq!(import_source(args.into_iter()).unwrap(), Some(path));
        assert!(import_source(["--import-data".into(), ".".into()].into_iter()).is_err());
        assert!(import_source(["--import-data".into()].into_iter()).is_err());
        assert!(import_source(["--autostart".into()].into_iter())
            .unwrap()
            .is_none());
        assert!(!serde_json::to_string(&PathBuf::from("a\nquit"))
            .unwrap()
            .contains('\n'));
    }

    #[test]
    fn packaged_command_uses_private_interpreter_and_no_source_override() {
        let root = env::temp_dir().join(format!("cloud-nte-test-{}", std::process::id()));
        let paths = Paths {
            engine: root.join("engine"),
            data: root.join("data"),
            work: root.join("runtime"),
            assets: root.join("runtime/assets"),
            source: None,
            no_update: true,
        };
        let lock = paths.init().unwrap();
        assert!(paths.init().is_err());
        let command = paths.launcher(true).unwrap();
        assert_eq!(command.get_program(), paths.uv());
        let envs: std::collections::HashMap<_, _> = command.get_envs().collect();
        assert_eq!(
            envs[std::ffi::OsStr::new("CLOUD_NTE_RUNTIME")].unwrap(),
            "zip"
        );
        assert_eq!(
            envs[std::ffi::OsStr::new("CLOUD_NTE_AUTO_UPDATE")].unwrap(),
            "0"
        );
        assert_eq!(envs[std::ffi::OsStr::new("CLOUD_NTE_DESKTOP_SOURCE")], None);
        assert!(command.get_args().any(|arg| arg == "--managed-python"));
        assert!(command.get_args().any(|arg| arg == "utf8"));
        for (_, url) in PYTHON_MIRRORS {
            let cmd = python_install(&paths, Some(url)).unwrap();
            assert_eq!(cmd.get_program(), paths.uv());
            let args: Vec<_> = cmd.get_args().collect();
            assert_eq!(args[5], "--mirror");
            assert_eq!(args[6], std::ffi::OsStr::new(url));
        }
        assert!(!python_install(&paths, None)
            .unwrap()
            .get_args()
            .any(|a| a == "--mirror"));
        drop(command);
        drop(lock);
        fs::remove_dir_all(root).unwrap();
    }
}
