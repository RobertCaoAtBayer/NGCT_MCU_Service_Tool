import json
import os

HISTORY_MAX = 50
HISTORY_FILENAME = "debug_command_history.json"
APP_DIR_NAME = "ActargoS"


def app_data_dir() -> str:
    if os.name == "nt":
        root = os.environ.get("APPDATA") or os.path.expanduser("~")
    else:
        root = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(root, APP_DIR_NAME)


def default_history_path() -> str:
    return os.path.join(app_data_dir(), HISTORY_FILENAME)


def strip_command(text: str) -> str:
    return text.strip()


def _dedupe_keep_last(commands: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for cmd in reversed(commands):
        if cmd in seen:
            continue
        seen.add(cmd)
        out.append(cmd)
    out.reverse()
    return out


class CommandHistory:
    def __init__(self, path: str | None = None, max_n: int = HISTORY_MAX):
        self.path = path or default_history_path()
        self.max_n = max_n
        self.commands: list[str] = []
        self._index: int | None = None
        self._draft = ""
        self.load()

    def load(self) -> None:
        try:
            with open(self.path, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, json.JSONDecodeError):
            self.commands = []
            return
        raw = data.get("commands") if isinstance(data, dict) else data
        if not isinstance(raw, list):
            self.commands = []
            return
        commands: list[str] = []
        for item in raw:
            if isinstance(item, str):
                cmd = strip_command(item)
                if cmd:
                    commands.append(cmd)
        self.commands = _dedupe_keep_last(commands)[-self.max_n :]

    def save(self) -> None:
        parent = os.path.dirname(self.path)
        try:
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(self.path, "w", encoding="utf-8") as handle:
                json.dump({"commands": self.commands}, handle, indent=2)
                handle.write("\n")
        except OSError:
            return

    def record(self, command: str) -> None:
        cmd = strip_command(command)
        if not cmd:
            return
        self.commands = [item for item in self.commands if item != cmd]
        self.commands.append(cmd)
        if len(self.commands) > self.max_n:
            self.commands = self.commands[-self.max_n :]
        self._index = None
        self._draft = ""
        self.save()

    def newest_first(self) -> list[str]:
        return list(reversed(self.commands))

    def reset_recall(self) -> None:
        self._index = None
        self._draft = ""

    def recall_older(self, current_text: str) -> str | None:
        if not self.commands:
            return None
        if self._index is None:
            self._draft = current_text
            self._index = len(self.commands) - 1
        elif self._index > 0:
            self._index -= 1
        else:
            return None
        return self.commands[self._index]

    def recall_newer(self, _current_text: str) -> str | None:
        if self._index is None:
            return None
        if self._index < len(self.commands) - 1:
            self._index += 1
            return self.commands[self._index]
        self._index = None
        draft = self._draft
        self._draft = ""
        return draft
