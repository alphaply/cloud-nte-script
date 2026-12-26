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

use crate::{handle_event, show_failure, show_progress, shutdown, Action, Event};

const PYTHON_MIRROR: &str =
    "https://ghfast.top/https://github.com/astral-sh/python-build-standalone/releases/download";

#[derive(Clone, Debug)]
pub struct Paths {
    pub data: PathBuf,
    work: PathBuf,
    assets: PathBuf,
    engine: PathBuf,
    source: Option<PathBuf>,
    no_update: bool,
}

fn setting(key: &str, default: PathBuf) -> PathBuf {
    env::var_os(key)
        .filter(|v| !v.is_empty())
        .map(PathBuf::from)
        .unwrap_or(default)
}

impl Paths {
    pub fn resolve(resources: Option<PathBuf>) -> io::Result<Self> {
        let folder = if cfg!(target_os = "linux") {
            "cloud-nte"
        } else {
            "CloudNTE"
        };
        let default = dirs::data_local_dir().ok_or_else(|| io::Error::other("无法定位用户目录"))?;
        let home = setting("CLOUD_NTE_DESKTOP_HOME", default.join(folder));
        let work = setting("CLOUD_NTE_DESKTOP_RUNTIME", home.join("runtime"));
        let data = setting("CLOUD_NTE_DATA_DIR", home.join("data"));
        let dev = cfg!(debug_assertions) && !env::args().any(|arg| arg == "--packaged");
        let repo = Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap();
        let source = dev.then(|| setting("CLOUD_NTE_DESKTOP_SOURCE", repo.to_path_buf()));
        let engine = if dev {
            Path::new(env!("CARGO_MANIFEST_DIR")).join("resources")
        } else {
            resources
                .ok_or_else(|| io::Error::other("无法定位桌面安装包资源"))?
                .join("engine")
        };
        let assets = source
            .as_ref()
            .map(|p| p.join(".runtime"))
            .filter(|p| p.join("manifest.json").is_file())
            .unwrap_or_else(|| work.join("assets"));
        let assets = setting("CLOUD_NTE_RUNTIME_DIR", assets);
        for p in [&work, &data, &assets, &engine] {
            if !p.is_absolute() {
                return Err(io::Error::other("请使用绝对路径设置桌面目录"));
            }
        }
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
        if self.work.starts_with(&self.data)
            || self.data.starts_with(&self.work)
            || self.assets.starts_with(&self.data)
            || self.data.starts_with(&self.assets)
        {
            return Err(io::Error::other("用户数据与托管运行目录必须分开"));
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
            .args(["-I", "-B", "-u"])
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

fn python(app: &AppHandle, paths: &Paths, actions: &Receiver<Action>) -> io::Result<bool> {
    if paths.source.is_some() {
        return Ok(true);
    }
    for mirror in [None, Some(PYTHON_MIRROR)] {
        show_progress(
            app,
            10,
            if mirror.is_some() {
                "正在通过备用镜像获取 Python 3.12"
            } else {
                "正在准备便携 Python 3.12"
            },
        );
        let mut cmd = paths.command(&paths.uv())?;
        cmd.args(["python", "install", "3.12", "--no-bin", "--no-registry"])
            .stdin(Stdio::null())
            .stdout(Stdio::null());
        if let Some(url) = mirror {
            cmd.arg("--mirror").arg(url);
        }
        let mut child = spawn(cmd)?;
        let started = Instant::now();
        loop {
            if let Some(status) = child.try_wait()? {
                if status.success() {
                    return Ok(true);
                }
                break;
            }
            if started.elapsed() > Duration::from_secs(240) {
                child.kill()?;
                break;
            }
            if let Ok(Action::Quit) = actions.recv_timeout(Duration::from_millis(120)) {
                child.kill()?;
                return Ok(false);
            }
        }
    }
    Err(io::Error::other("便携 Python 下载失败，请检查网络后重试"))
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
            if (closing || quit_after_update) && status.success() {
                return Ok(());
            }
            return Err(io::Error::other(failure.unwrap_or_else(|| {
                format!("本地服务意外退出（{status}），请查看日志后重试。")
            })));
        }
        if timeout.is_some_and(|deadline| Instant::now() >= deadline) {
            // No response from the managed tree after the graceful shutdown window.
            child.kill()?;
            return Ok(());
        }
        if let Ok(action) = actions.recv_timeout(Duration::from_millis(120)) {
            match action {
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
        shell.state.lock().unwrap().phase = "starting";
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
        drop(command);
        drop(lock);
        fs::remove_dir_all(root).unwrap();
    }
}
