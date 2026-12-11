"""Write the OpenAPI document the frontend's types are generated from.

uv run python -m scripts.export_openapi ../frontend/src/api/openapi.json
"""

import json
import sys
from pathlib import Path

from app.main import create_app

out = Path(sys.argv[1])
out.write_text(json.dumps(create_app().openapi(), indent=2, sort_keys=True) + "\n")
print(f"wrote {out}")
