import os

__version__ = (os.environ.get("CLOUD_NTE_APP_VERSION") or "0.1.5.3").removeprefix("v")
