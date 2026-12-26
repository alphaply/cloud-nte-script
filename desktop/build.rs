fn main() {
    if std::env::var("PROFILE").as_deref() == Ok("release") {
        let target = std::env::var("TARGET").expect("Cargo TARGET");
        let dist = std::path::Path::new("resources/dist");
        let uv = if target.contains("windows") {
            "uv.exe"
        } else {
            "uv"
        };
        let staged = std::fs::read_to_string(dist.join("target.txt")).unwrap_or_default();
        assert!(
            staged.trim() == target
                && [uv, "application.zip", "application.sha256"]
                    .iter()
                    .all(|f| dist.join(f).is_file()),
            "请先构建主 WebUI 和诊断台，然后在仓库根目录运行 python desktop/prepare.py --target {target}"
        );
    }
    tauri_build::build()
}
