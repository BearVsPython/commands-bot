from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = PACKAGE_ROOT.parent
COMMANDS_FILE = PROJECT_ROOT / "commands.json"
STATE_FILE = PROJECT_ROOT / "state.json"
TOKEN_DATABASE_FILE = PROJECT_ROOT / "tokens.db"
COMMANDS_PAGE = PACKAGE_ROOT / "web" / "templates" / "commands.html"
STATIC_DIRECTORY = PACKAGE_ROOT / "web" / "static"
