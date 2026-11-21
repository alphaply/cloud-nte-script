import json
from pathlib import Path

from cloud_nte.web.api import create_app

target = Path(__file__).resolve().parents[1] / "build" / "openapi.json"
target.parent.mkdir(exist_ok=True)
target.write_text(
    json.dumps(create_app().openapi(), ensure_ascii=False, indent=2), encoding="utf-8"
)
print("Exported OpenAPI schema to build/openapi.json")
