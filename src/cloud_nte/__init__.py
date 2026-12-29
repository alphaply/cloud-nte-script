import os

__version__ = (os.environ.get("CLOUD_NTE_APP_VERSION") or "1.0.3").removeprefix("v")
