"""Shared import-path setup for scripts run directly from the project checkout."""

import sys
from pathlib import Path


def ensure_project_root_on_path() -> None:
    """Put the directory containing ``text_to_sql`` first on ``sys.path``."""
    project_root = str(Path(__file__).resolve().parents[1])
    if sys.path and sys.path[0] == project_root:
        return
    if project_root in sys.path:
        sys.path.remove(project_root)
    sys.path.insert(0, project_root)
