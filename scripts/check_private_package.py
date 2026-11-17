"""Fail a release before pushing to an existing public container package."""

import json
import os
import sys
import urllib.error
import urllib.request

owner, name = os.environ["GITHUB_REPOSITORY"].split("/")
request = urllib.request.Request(
    f"https://api.github.com/users/{owner}/packages/container/{name}",
    headers={"Authorization": "Bearer " + os.environ["GH_TOKEN"],
             "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"},
)
try:
    with urllib.request.urlopen(request, timeout=20) as response:
        package = json.load(response)
    if package["visibility"] != "private":
        raise SystemExit("Refusing to publish: container package is not private")
except urllib.error.HTTPError as error:
    if error.code != 404 or "--require-existing" in sys.argv:
        raise SystemExit(f"Cannot verify container package visibility: HTTP {error.code}") from None
