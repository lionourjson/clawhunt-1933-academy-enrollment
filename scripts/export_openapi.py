"""Export the OpenAPI schema (openapi.json at the repo root).

Usage: python -m scripts.export_openapi  (or python scripts/export_openapi.py
from the repo root; PYTHONPATH=. is required — run from the repo root).
"""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.main import app  # noqa: E402

out = Path(__file__).resolve().parent.parent / "openapi.json"
spec = app.openapi()
out.write_text(json.dumps(spec, ensure_ascii=False, indent=1), encoding="utf-8")
print(f"openapi.json written to {out} ({out.stat().st_size} bytes)")
print("paths:", ", ".join(sorted(spec["paths"].keys())))
