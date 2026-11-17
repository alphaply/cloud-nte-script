import multiprocessing
import sys

# Windows services and redirected terminals may use a non-Chinese ANSI code
# page. Set the native process streams before spawning workers or printing logs.
for stream in (sys.stdout, sys.stderr):
    if hasattr(stream, "reconfigure"):
        stream.reconfigure(encoding="utf-8", errors="backslashreplace")

if __name__ == "__main__":
    multiprocessing.freeze_support()
    from cloud_nte.cli import main

    if sys.platform == "darwin" and sys.stdout is None:
        from platformdirs import user_data_path

        log_dir = user_data_path("CloudNTE", appauthor=False)
        log_dir.mkdir(parents=True, exist_ok=True)
        sys.stdout = sys.stderr = (log_dir / "launcher.log").open("a", encoding="utf-8")

    if len(sys.argv) == 1:
        sys.argv.append("--open")
    main()
