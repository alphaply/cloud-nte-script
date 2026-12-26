//! Never redirect account data. Relocate conflicting defaults before creating any files.
use std::{
    env,
    path::{Path, PathBuf},
};

pub(super) const USER_FOLDER: &str = if cfg!(target_os = "linux") {
    "cloud-nte"
} else {
    "CloudNTE"
};

pub(super) fn setting(key: &str) -> Option<PathBuf> {
    let path = PathBuf::from(env::var_os(key).filter(|v| !v.is_empty())?);
    Some(expand_home(path))
}

fn expand_home(path: PathBuf) -> PathBuf {
    if let (Ok(rest), Some(home)) = (path.strip_prefix("~"), dirs::home_dir()) {
        return home.join(rest);
    }
    path
}

// Resolve aliases in the existing part even on the first run, before creating any directories.
fn resolved(path: &Path) -> PathBuf {
    for ancestor in path.ancestors() {
        if let Ok(mut real) = ancestor.canonicalize() {
            for part in path.strip_prefix(ancestor).unwrap().components() {
                if part == std::path::Component::ParentDir {
                    real.pop();
                } else {
                    real.push(part);
                    // ".." after a missing component may lead back to an existing symlink.
                    if let Ok(target) = real.canonicalize() {
                        real = target;
                    }
                }
            }
            #[cfg(any(target_os = "macos", windows))]
            let real = PathBuf::from(real.to_string_lossy().to_lowercase());
            return real;
        }
    }
    path.to_owned()
}

pub(super) fn overlap(a: &Path, b: &Path) -> bool {
    let (a, b) = (resolved(a), resolved(b));
    a.starts_with(&b) || b.starts_with(&a)
}

// The Python launcher selects an imported data-<uuid> only after uv starts.
// Keep the managed interpreter and browser out of every such slot, including pending imports.
fn in_import_slot(home: &Path, path: &Path) -> bool {
    let path = resolved(path);
    path.strip_prefix(resolved(home))
        .ok()
        .and_then(|p| p.iter().next())
        .and_then(|part| part.to_str()?.strip_prefix("data-"))
        .is_some_and(|id| id.len() == 32 && id.bytes().all(|byte| byte.is_ascii_hexdigit()))
}

pub(super) fn directories(home: &Path, dev_assets: Option<PathBuf>) -> (PathBuf, PathBuf, PathBuf) {
    Overrides {
        data: setting("CLOUD_NTE_DATA_DIR"),
        work: setting("CLOUD_NTE_DESKTOP_RUNTIME"),
        assets: setting("CLOUD_NTE_RUNTIME_DIR"),
    }
    .directories(home, dirs::cache_dir(), dev_assets)
}

// A user choosing the entire home directory also covers the normal cache. On macOS
// TMPDIR is usually private to the logged-in user. Never install into a shared /tmp.
#[cfg(unix)]
fn private_temp() -> Option<PathBuf> {
    use std::os::unix::fs::MetadataExt;
    let temp = env::temp_dir();
    let meta = temp.metadata().ok()?;
    let owner = dirs::home_dir()?.metadata().ok()?.uid();
    (meta.uid() == owner && meta.mode() & 0o077 == 0).then_some(temp)
}

#[derive(Default)]
struct Overrides {
    data: Option<PathBuf>,
    work: Option<PathBuf>,
    assets: Option<PathBuf>,
}

impl Overrides {
    fn directories(
        self,
        home: &Path,
        cache: Option<PathBuf>,
        dev_assets: Option<PathBuf>,
    ) -> (PathBuf, PathBuf, PathBuf) {
        let fixed_data = self.data.is_some();
        let fixed_work = self.work.is_some();
        let data = self.data.unwrap_or_else(|| home.join("data"));
        let occupied = |p: &Path| overlap(&data, p) || (!fixed_data && in_import_slot(home, p));
        let mut work = self.work.unwrap_or_else(|| home.join("runtime"));
        // A legacy CLI may already keep its database directly in CloudNTE. Never redirect data.
        if !(fixed_data && fixed_work) && occupied(&work) {
            let sibling = home.file_name().map(|name| {
                let mut name = name.to_owned();
                name.push("-runtime");
                home.with_file_name(name)
            });
            let candidates = [
                Some(home.join("runtime")),
                sibling,
                cache.map(|p| p.join(USER_FOLDER).join("runtime")),
                dirs::home_dir().map(|p| p.join(".cache").join(USER_FOLDER).join("runtime")),
                #[cfg(unix)]
                private_temp().map(|p| p.join(USER_FOLDER).join("runtime")),
            ];
            if let Some(safe) = candidates.into_iter().flatten().find(|p| !occupied(p)) {
                work = safe;
            }
        }
        let app = work.join("app");
        // Keep explicit pairs intact so Paths::init can explain the conflict with both paths.
        let assets = self
            .assets
            .filter(|p| {
                if occupied(p) {
                    fixed_data
                } else {
                    fixed_work || !overlap(p, &app)
                }
            })
            .or_else(|| {
                [dev_assets, Some(work.join("assets"))]
                    .into_iter()
                    .flatten()
                    .find(|p| !occupied(p) && !overlap(p, &app))
            })
            .unwrap_or_else(|| work.join("browser-cache"));
        (data, work, assets)
    }
}

#[cfg(test)]
mod tests {
    use super::super::Paths;
    use super::*;
    use std::fs;

    fn layout(home: &Path, overrides: Overrides) -> Paths {
        let (data, work, assets) = overrides.directories(home, None, None);
        Paths {
            data,
            work,
            assets,
            engine: home.join("engine"),
            source: None,
            no_update: true,
        }
    }

    #[test]
    fn default_and_imported_data_stay_in_place() {
        let home = env::temp_dir().join("Application Support/CloudNTE");
        let paths = layout(&home, Overrides::default());
        assert_eq!(paths.data, home.join("data"));
        assert_eq!(paths.work, home.join("runtime"));
        assert_eq!(paths.assets, paths.work.join("assets"));
        let slot = home.join(format!("data-{}", "a".repeat(32)));
        let custom = layout(
            &home,
            Overrides {
                work: Some(slot.join("python")),
                assets: Some(slot.join("chrome")),
                ..Overrides::default()
            },
        );
        assert_eq!(custom.work, paths.work);
        assert_eq!(custom.assets, paths.assets);
    }

    #[test]
    fn tilde_expands_only_as_a_whole_path_component() {
        let suffix = "Library/Application Support/CloudNTE";
        if let Some(user) = dirs::home_dir() {
            assert_eq!(expand_home(Path::new("~").join(suffix)), user.join(suffix));
        }
        assert_eq!(expand_home("~copy/data".into()), Path::new("~copy/data"));
    }

    #[test]
    fn legacy_cli_home_never_becomes_a_runtime_or_loses_its_data() {
        let root = env::temp_dir().join(format!("cloud-nte-legacy-{}", std::process::id()));
        let home = root.join("Library/Application Support/CloudNTE");
        fs::create_dir_all(&home).unwrap();
        let database = home.join("cloud-nte.db");
        fs::write(&database, b"existing").unwrap();
        let paths = layout(
            &home,
            Overrides {
                data: Some(home.clone()),
                ..Overrides::default()
            },
        );
        let lock = paths.init().unwrap();
        assert_eq!(paths.data, home);
        assert_eq!(paths.work, home.with_file_name("CloudNTE-runtime"));
        assert_eq!(paths.assets, paths.work.join("assets"));
        assert!(!home.join("runtime").exists());
        assert_eq!(fs::read(database).unwrap(), b"existing");
        drop(lock);
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn data_ancestor_equality_and_descendant_move_only_implicit_paths() {
        let root = env::temp_dir().join("cloud-nte-overlap");
        let home = root.join("Application Support/CloudNTE");
        let cache = root.join("Caches");
        for data in [
            root.clone(),
            root.join("Application Support"),
            home.join("runtime"),
            home.join("runtime/db"),
        ] {
            let (selected, work, assets) = Overrides {
                data: Some(data.clone()),
                ..Overrides::default()
            }
            .directories(&home, Some(cache.clone()), Some(data.join(".runtime")));
            assert_eq!(selected, data);
            assert!(!overlap(&data, &work) && !overlap(&data, &assets));
            assert_eq!(assets, work.join("assets"));
        }
        let paths = layout(
            &home,
            Overrides {
                work: Some(home.clone()),
                ..Overrides::default()
            },
        );
        assert_eq!(paths.data, home.join("data"));
        assert_eq!(paths.work, home.join("runtime"));
    }

    #[test]
    fn explicit_conflicts_name_both_paths_and_the_setting_before_creating_files() {
        let root = env::temp_dir().join(format!("cloud-nte-conflict-{}", std::process::id()));
        let data = root.join("登录 数据");
        let bad = data.join("子目录");
        for (work, assets, key) in [
            (Some(bad.clone()), None, "CLOUD_NTE_DESKTOP_RUNTIME"),
            (None, Some(bad.clone()), "CLOUD_NTE_RUNTIME_DIR"),
        ] {
            let paths = layout(
                &root,
                Overrides {
                    data: Some(data.clone()),
                    work,
                    assets,
                },
            );
            let message = paths.init().unwrap_err().to_string();
            assert!(message.contains(&format!("「{}」", data.display())));
            assert!(message.contains(&format!("「{}」", bad.display())));
            assert!(message.contains(&format!("取消设置 {key}")));
            assert!(!root.exists());
        }
    }

    #[cfg(unix)]
    #[test]
    fn symlinked_parent_and_uncreated_paths_are_checked_before_startup() {
        let root = env::temp_dir().join(format!("cloud-nte-links-{}", std::process::id()));
        let home = root.join("CloudNTE");
        fs::create_dir_all(home.join("data")).unwrap();
        fs::create_dir(home.join("runtime")).unwrap();
        std::os::unix::fs::symlink(home.join("data"), home.join("runtime/assets")).unwrap();
        let paths = layout(&home, Overrides::default());
        assert!(!overlap(&paths.assets, &paths.data));
        assert!(overlap(
            &home.join("runtime/assets/not-created/../db"),
            &paths.data
        ));
        assert!(overlap(
            &home.join("missing/../runtime/assets/db"),
            &paths.data
        ));
        fs::remove_dir_all(root).unwrap();
    }
}
