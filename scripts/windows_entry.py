import multiprocessing
import sys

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
