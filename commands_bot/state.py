import asyncio
from copy import deepcopy
import json
import logging
from pathlib import Path
from tempfile import NamedTemporaryFile

from .actions import (
    ACTION_REGISTRY,
    STATE_NAME_PATTERN,
    ActionContext,
    ActionOutput,
    is_finite_number,
)


LOGGER = logging.getLogger("Bot")
DEFAULT_STATE: dict[str, object] = {"missed_shots": 0, "notes": []}


def _is_json_value(value: object) -> bool:
    if value is None or isinstance(value, (str, bool, int)):
        return True
    if isinstance(value, float):
        return is_finite_number(value)
    if isinstance(value, list):
        return all(_is_json_value(item) for item in value)
    if isinstance(value, dict):
        return all(isinstance(key, str) and _is_json_value(item) for key, item in value.items())
    return False


def validate_state_values(data: object) -> dict[str, object]:
    if not isinstance(data, dict):
        raise ValueError("State must be an object.")
    if not all(
        isinstance(name, str)
        and STATE_NAME_PATTERN.fullmatch(name)
        and _is_json_value(value)
        for name, value in data.items()
    ):
        raise ValueError("State variable names and values must be valid JSON.")
    return deepcopy(data)


def write_json_atomically(path: Path, data: object) -> None:
    temporary_path: Path | None = None
    try:
        with NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            delete=False,
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
            json.dump(data, temporary_file, ensure_ascii=False, indent=2, allow_nan=False)
            temporary_file.write("\n")
        temporary_path.replace(path)
    except (OSError, ValueError):
        LOGGER.exception("Failed to save JSON data to %s", path)
        if temporary_path is not None:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError:
                LOGGER.exception("Failed to remove temporary JSON file %s", temporary_path)
        raise


class PersistentState:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = asyncio.Lock()
        self._data = self._load()

    @property
    def values(self) -> dict[str, object]:
        return deepcopy(self._data)

    def _load(self) -> dict[str, object]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return deepcopy(DEFAULT_STATE)
        except (OSError, ValueError) as error:
            raise RuntimeError(f"Could not load bot state from {self.path}: {error}") from error

        try:
            return validate_state_values(data)
        except ValueError as error:
            raise RuntimeError(f"Bot state in {self.path} is invalid: {error}") from error

    async def replace(self, values: object) -> None:
        updated = validate_state_values(values)
        async with self._lock:
            write_json_atomically(self.path, updated)
            self._data = updated

    async def apply_actions(
        self,
        actions: list[dict[str, object]],
        *,
        user: str,
        args: str,
    ) -> tuple[dict[str, object], list[ActionOutput]]:
        async with self._lock:
            updated = deepcopy(self._data)
            context = ActionContext(state=updated, user=user, args=args, outputs=[])
            for action in actions:
                action_type = action.get("type")
                action_class = ACTION_REGISTRY.get(action_type) if isinstance(action_type, str) else None
                if action_class is None:
                    raise ValueError(f"Unsupported command action: {action_type!r}.")
                await action_class.execute(action, context)

            if context.state_changed:
                write_json_atomically(self.path, updated)
            self._data = updated
            return deepcopy(updated), context.outputs
