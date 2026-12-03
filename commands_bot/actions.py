import asyncio
from abc import ABC, abstractmethod
from copy import deepcopy
from dataclasses import dataclass
import json
import math
import re
import string
from typing import ClassVar, Literal
from urllib.parse import urlsplit

import aiohttp

STATE_NAME_PATTERN = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]{0,49}$")
STATE_REFERENCE_PATTERN = re.compile(r"\{state\.([a-zA-Z_][a-zA-Z0-9_]*)\}")
COMMAND_FIELDS = {"user", "args"}


def is_finite_number(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def validate_template(template: str, *, allowed_fields: set[str]) -> None:
    try:
        fields: set[str] = set()
        for _, field_name, format_spec, conversion in string.Formatter().parse(template):
            if field_name is None:
                continue
            if format_spec or conversion:
                raise ValueError
            fields.add(field_name)
    except ValueError as error:
        raise ValueError("Template contains invalid formatting.") from error
    if fields - allowed_fields:
        raise ValueError(f"Template may only use {', '.join(sorted(allowed_fields))}.")


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"Invalid JSON constant: {value}")


@dataclass(frozen=True)
class ActionOutput:
    template: str
    state_values: dict[str, object]
    destination: Literal["reply", "send"]


@dataclass
class ActionContext:
    state: dict[str, object]
    user: str
    args: str
    outputs: list[ActionOutput]
    state_changed: bool = False


class ActionExecutionError(RuntimeError):
    pass


class CommandAction(ABC):
    registry: ClassVar[dict[str, type["CommandAction"]]] = {}
    action_type: ClassVar[str | None] = None
    label: ClassVar[str] = ""
    description: ClassVar[str] = ""
    fields: ClassVar[tuple[dict[str, object], ...]] = ()
    default_for_new_command: ClassVar[bool] = False

    def __init_subclass__(cls, **kwargs: object) -> None:
        super().__init_subclass__(**kwargs)
        if cls.action_type is None:
            return
        if cls.action_type in CommandAction.registry:
            raise RuntimeError(f"Duplicate command action type: {cls.action_type}")
        CommandAction.registry[cls.action_type] = cls

    @classmethod
    def editor_schema(cls) -> dict[str, object]:
        return {
            "type": cls.action_type,
            "label": cls.label,
            "description": cls.description,
            "fields": [dict(field) for field in cls.fields],
            "default_for_new_command": cls.default_for_new_command,
        }

    @classmethod
    def _check_shape(cls, action: dict[str, object], command_name: str) -> None:
        expected_fields = {"type", *(field["name"] for field in cls.fields)}
        unsupported_fields = set(action) - expected_fields
        if unsupported_fields:
            raise ValueError(
                f"{cls.label} action on !{command_name} has unsupported fields: "
                f"{', '.join(sorted(unsupported_fields))}."
            )

    @classmethod
    @abstractmethod
    def validate(
        cls,
        action: dict[str, object],
        *,
        command_name: str,
        state_values: dict[str, object],
    ) -> dict[str, object]:
        raise NotImplementedError

    @classmethod
    @abstractmethod
    async def execute(cls, action: dict[str, object], context: ActionContext) -> None:
        raise NotImplementedError

    @classmethod
    def requires_arguments(cls, _action: dict[str, object]) -> bool:
        del _action
        return False


class ChatMessageAction(CommandAction):
    response_mode: ClassVar[Literal["reply", "send"]]

    @classmethod
    def validate(
        cls,
        action: dict[str, object],
        *,
        command_name: str,
        state_values: dict[str, object],
    ) -> dict[str, object]:
        cls._check_shape(action, command_name)
        response = action.get("response")
        if not isinstance(response, str) or not response.strip() or len(response) > 450:
            raise ValueError(f"{cls.label} action on !{command_name} needs a message of 1-450 characters.")

        references = STATE_REFERENCE_PATTERN.findall(response)
        response_without_state_refs = STATE_REFERENCE_PATTERN.sub("", response)
        validate_template(response_without_state_refs, allowed_fields=COMMAND_FIELDS)
        for reference in references:
            value = state_values.get(reference)
            if reference not in state_values:
                raise ValueError(
                    f"{cls.label} action on !{command_name} references missing state variable '{reference}'."
                )
            if isinstance(value, dict):
                raise ValueError(
                    f"{cls.label} action on !{command_name} can display only scalar or list state variables."
                )

        return {"type": cls.action_type, "response": response}

    @classmethod
    async def execute(cls, action: dict[str, object], context: ActionContext) -> None:
        response = action["response"]
        if not isinstance(response, str):
            raise ValueError(f"{cls.label} actions require a message template.")
        context.outputs.append(
            ActionOutput(response, deepcopy(context.state), cls.response_mode)
        )


class ReplyAction(ChatMessageAction):
    action_type = "reply"
    label = "Reply"
    description = "Send a chat reply. Supports {user}, {args}, scalar state values, and comma-separated lists."
    response_mode = "reply"
    default_for_new_command = True
    fields = (
        {
            "name": "response",
            "label": "Message",
            "control": "textarea",
            "default": "Hi {user}!",
            "max_length": 450,
            "title": "Use {user}, {args}, or {state.variable_name} for a scalar or comma-separated list value.",
        },
    )


class SendAction(ChatMessageAction):
    action_type = "send"
    label = "Send"
    description = "Send a chat message without replying to a specific message."
    response_mode = "send"
    fields = (
        {
            "name": "response",
            "label": "Message",
            "control": "textarea",
            "default": "Hi {user}!",
            "max_length": 450,
            "title": "Use {user}, {args}, or {state.variable_name} for a scalar or comma-separated list value.",
        },
    )


class IncrementAction(CommandAction):
    action_type = "increment"
    label = "Increment"
    description = "Add an amount to a number state variable."
    fields = (
        {
            "name": "variable",
            "label": "Number variable",
            "control": "state-variable",
            "state_type": "number",
            "empty_text": "Add a number variable first",
            "title": "Choose a number state variable.",
        },
        {
            "name": "amount",
            "label": "Amount",
            "control": "number",
            "default": 1,
            "step": "any",
        },
    )

    @classmethod
    def validate(
        cls,
        action: dict[str, object],
        *,
        command_name: str,
        state_values: dict[str, object],
    ) -> dict[str, object]:
        cls._check_shape(action, command_name)
        variable = action.get("variable")
        if not isinstance(variable, str) or not STATE_NAME_PATTERN.fullmatch(variable):
            raise ValueError(f"Command !{command_name} has an invalid state variable name.")
        current = state_values.get(variable)
        if variable not in state_values:
            raise ValueError(f"Command !{command_name} references missing state variable '{variable}'.")
        if not is_finite_number(current):
            raise ValueError(f"Increment action on !{command_name} requires a numeric state variable.")

        amount = action.get("amount", 1)
        if not is_finite_number(amount):
            raise ValueError(f"Increment action on !{command_name} requires a finite amount.")
        return {"type": cls.action_type, "variable": variable, "amount": amount}

    @classmethod
    async def execute(cls, action: dict[str, object], context: ActionContext) -> None:
        variable = action["variable"]
        amount = action["amount"]
        current = context.state.get(variable)
        if (
            not isinstance(variable, str)
            or variable not in context.state
            or not is_finite_number(current)
            or not is_finite_number(amount)
        ):
            raise ValueError("Increment actions require a numeric state variable and finite amount.")
        result = current + amount
        if isinstance(result, float) and not math.isfinite(result):
            raise ValueError("Increment action produced a non-finite value.")
        context.state[variable] = result
        context.state_changed = True


class AppendAction(CommandAction):
    action_type = "append"
    label = "Append"
    description = "Add text to a list state variable."
    fields = (
        {
            "name": "variable",
            "label": "List variable",
            "control": "state-variable",
            "state_type": "list",
            "empty_text": "Add a list variable first",
            "title": "Choose a list state variable.",
        },
        {
            "name": "value",
            "label": "Value to append",
            "control": "text",
            "default": "{args}",
            "max_length": 450,
            "title": "Use {args} for command text or {user} for the chatter's name.",
        },
    )

    @classmethod
    def validate(
        cls,
        action: dict[str, object],
        *,
        command_name: str,
        state_values: dict[str, object],
    ) -> dict[str, object]:
        cls._check_shape(action, command_name)
        variable = action.get("variable")
        if not isinstance(variable, str) or not STATE_NAME_PATTERN.fullmatch(variable):
            raise ValueError(f"Command !{command_name} has an invalid state variable name.")
        current = state_values.get(variable)
        if variable not in state_values:
            raise ValueError(f"Command !{command_name} references missing state variable '{variable}'.")
        if not isinstance(current, list):
            raise ValueError(f"Append action on !{command_name} requires a list state variable.")

        value = action.get("value")
        if not isinstance(value, str) or len(value) > 450:
            raise ValueError(f"Append action on !{command_name} needs a value of at most 450 characters.")
        validate_template(value, allowed_fields=COMMAND_FIELDS)
        return {"type": cls.action_type, "variable": variable, "value": value}

    @classmethod
    async def execute(cls, action: dict[str, object], context: ActionContext) -> None:
        variable = action["variable"]
        value = action["value"]
        current = context.state.get(variable)
        if not isinstance(variable, str) or not isinstance(current, list) or not isinstance(value, str):
            raise ValueError("Append actions require a list state variable and string value.")
        current.append(value.format(user=context.user, args=context.args))
        context.state_changed = True

    @classmethod
    def requires_arguments(cls, action: dict[str, object]) -> bool:
        value = action.get("value")
        return isinstance(value, str) and "{args}" in value

#class ClearAction(CommandAction):
#    action_type = "clear"
#    label = "Clear"
#    description = "Remove all items from a list state variable."
#    fields = (
#        {
#            "name": "variable",
#            "label": "List variable",
#            "control": "state-variable",
#            "state_type": "list",
#            "empty_text": "Add a list variable first",
#            "title": "Choose a list state variable.",
#        },
#    )
#
#    @classmethod
#    def validate(
#        cls,
#        action: dict[str, object],
#        *,
#        command_name: str,
#        state_values: dict[str, object],
#    ) -> dict[str, object]:
#        cls._check_shape(action, command_name)
#        variable = action.get("variable")
#        if not isinstance(variable, str) or not STATE_NAME_PATTERN.fullmatch(variable):
#            raise ValueError(f"Command !{command_name} has an invalid state variable name.")
#        current = state_values.get(variable)
#        if variable not in state_values:
#            raise ValueError(f"Command !{command_name} references missing state variable '{variable}'.")
#        if not isinstance(current, list):
#            raise ValueError(f"Clear action on !{command_name} requires a list state variable.")
#        return {"type": cls.action_type, "variable": variable}
#
#    @classmethod
#    async def execute(cls, action: dict[str, object], context: ActionContext) -> None:
#        variable = action["variable"]
#        current = context.state.get(variable)
#        if not isinstance(variable, str) or not isinstance(current, list):
#            raise ValueError("Clear actions require a list state variable.")
#        current.clear()
#        context.state_changed = True


class HttpPostAction(CommandAction):
    action_type = "http_post"
    label = "HTTP POST"
    description = "Send a JSON POST request to a configured API endpoint."
    fields = (
        {
            "name": "url",
            "label": "API URL",
            "control": "text",
            "default": "",
            "max_length": 2048,
            "placeholder": "http://localhost:8080/action",
            "title": "Use an HTTP or HTTPS API URL. Redirects are not followed.",
        },
        {
            "name": "body",
            "label": "JSON body",
            "control": "textarea",
            "default": "{}",
            "max_length": 2000,
            "title": "Enter a JSON value. String values may include {user} and {args}.",
        },
    )

    @classmethod
    def validate(
        cls,
        action: dict[str, object],
        *,
        command_name: str,
        state_values: dict[str, object],
    ) -> dict[str, object]:
        del state_values
        cls._check_shape(action, command_name)
        url = action.get("url")
        if not isinstance(url, str) or len(url) > 2048:
            raise ValueError(f"HTTP POST action on !{command_name} needs a URL of at most 2048 characters.")
        if url:
            if url != url.strip() or any(character.isspace() for character in url):
                raise ValueError(f"HTTP POST action on !{command_name} has an invalid URL.")
            try:
                parsed_url = urlsplit(url)
                parsed_url.port
            except ValueError as error:
                raise ValueError(f"HTTP POST action on !{command_name} has an invalid URL.") from error
            if (
                parsed_url.scheme not in {"http", "https"}
                or not parsed_url.hostname
                or parsed_url.username is not None
                or parsed_url.password is not None
                or parsed_url.fragment
            ):
                raise ValueError(f"HTTP POST action on !{command_name} requires an HTTP or HTTPS URL.")

        body = action.get("body", "{}")
        if not isinstance(body, str) or len(body) > 2000:
            raise ValueError(f"HTTP POST action on !{command_name} needs a JSON body of at most 2000 characters.")
        try:
            json.loads(
                body,
                parse_constant=_reject_json_constant,
            )
        except (json.JSONDecodeError, ValueError) as error:
            raise ValueError(f"HTTP POST action on !{command_name} needs a valid JSON body.") from error
        return {"type": cls.action_type, "url": url, "body": body}

    @classmethod
    def _render_json_value(cls, value: object, *, user: str, args: str) -> object:
        if isinstance(value, str):
            return value.replace("{user}", user).replace("{args}", args)
        if isinstance(value, list):
            return [cls._render_json_value(item, user=user, args=args) for item in value]
        if isinstance(value, dict):
            return {
                key: cls._render_json_value(item, user=user, args=args)
                for key, item in value.items()
            }
        return value

    @classmethod
    async def execute(cls, action: dict[str, object], context: ActionContext) -> None:
        url = action.get("url")
        body = action.get("body")
        if not isinstance(url, str) or not url or not isinstance(body, str):
            raise ActionExecutionError("HTTP POST action needs a configured URL and JSON body.")
        payload = json.loads(body)
        payload = cls._render_json_value(payload, user=context.user, args=context.args)

        timeout = aiohttp.ClientTimeout(total=5)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(
                    url,
                    headers={"Content-Type": "application/json"},
                    json=payload,
                    allow_redirects=False,
                ) as response:
                    if not 200 <= response.status < 300:
                        raise ActionExecutionError(
                            f"HTTP POST request returned status {response.status}."
                        )
        except (aiohttp.ClientError, asyncio.TimeoutError) as error:
            raise ActionExecutionError("HTTP POST request failed.") from error

class HttpGetAction(CommandAction):
    action_type = "http_get"
    label = "HTTP GET"
    description = "Send a GET request to a configured API endpoint."
    fields = (
        {
            "name": "url",
            "label": "API URL",
            "control": "text",
            "default": "",
            "max_length": 2048,
            "placeholder": "http://localhost:8080/action",
            "title": "Use an HTTP or HTTPS API URL. Redirects are not followed.",
        },
    )

    @classmethod
    def validate(
        cls,
        action: dict[str, object],
        *,
        command_name: str,
        state_values: dict[str, object],
    ) -> dict[str, object]:
        del state_values
        cls._check_shape(action, command_name)
        url = action.get("url")
        if not isinstance(url, str) or len(url) > 2048:
            raise ValueError(f"HTTP GET action on !{command_name} needs a URL of at most 2048 characters.")
        if url:
            if url != url.strip() or any(character.isspace() for character in url):
                raise ValueError(f"HTTP GET action on !{command_name} has an invalid URL.")
            try:
                parsed_url = urlsplit(url)
                parsed_url.port
            except ValueError as error:
                raise ValueError(f"HTTP GET action on !{command_name} has an invalid URL.") from error
            if (
                parsed_url.scheme not in {"http", "https"}
                or not parsed_url.hostname
                or parsed_url.username is not None
                or parsed_url.password is not None
                or parsed_url.fragment
            ):
                raise ValueError(f"HTTP GET action on !{command_name} requires an HTTP or HTTPS URL.")
        return {"type": cls.action_type, "url": url}

    @classmethod
    async def execute(cls, action: dict[str, object], context: ActionContext) -> None:
        url = action.get("url")
        if not isinstance(url, str) or not url:
            raise ActionExecutionError("HTTP GET action needs a configured URL.")

        timeout = aiohttp.ClientTimeout(total=5)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(
                    url,
                    allow_redirects=False,
                ) as response:
                    if not 200 <= response.status < 300:
                        raise ActionExecutionError(
                            f"HTTP GET request returned status {response.status}."
                        )
        except (aiohttp.ClientError, asyncio.TimeoutError) as error:
            raise ActionExecutionError("HTTP GET request failed.") from error

ACTION_REGISTRY = CommandAction.registry
