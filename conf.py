"""Public configuration interface; settings live in ignored settings.json."""
from pathlib import Path
import json

_config_path = Path(__file__).resolve().with_name("settings.json")
if not _config_path.is_file():
    raise FileNotFoundError(
        "Private configuration missing. Copy settings.example.json to settings.json "
        "and edit your project settings before running scripts."
    )

with _config_path.open(encoding="utf-8") as _file:
    _settings = json.load(_file)
DEFAULT_PROJECT = _settings["DEFAULT_PROJECT"]
PROJECT_CONFIG = _settings["PROJECT_CONFIG"]
confgrps = _settings.get("confgrps", {})
plygrps = _settings.get("plygrps", {})
