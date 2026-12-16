"""Ultravox REST API client — handles auth, retries, and all endpoint calls."""

import logging
import os
import re
import time
from urllib.parse import quote

import requests

from ultravox_mcp import credentials
from ultravox_mcp.url_security import validate_public_https

BASE_URL = "https://api.ultravox.ai/api"
DEFAULT_PAGE_SIZE = 25
MESSAGES_DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 200
REQUEST_TIMEOUT_SECONDS = 30
MAX_RATE_RETRIES = 3
RETRY_BUDGET_SECONDS = 60
DEFAULT_RETRY_AFTER_SECONDS = 10

logger = logging.getLogger(__name__)


def _path_id(value, parameter: str) -> str:
    """Validate a plain identifier before URL quoting or any HTTP request."""
    if (
        isinstance(value, bool)
        or not isinstance(value, str | int)
        or str(value) in {".", ".."}
        or re.fullmatch(r"[A-Za-z0-9._~-]+", str(value)) is None
    ):
        raise ArgumentValidationError(
            f"VALIDATION_ERROR: {parameter} is not a plain identifier. "
            "Use only ASCII letters, digits, hyphens, underscores, periods or tildes, "
            "and not . or .. alone."
        )
    return quote(str(value), safe="")


class UltravoxClientError(RuntimeError):
    """A classified, safe-to-display Ultravox request failure.

    Every message has one shape: ``CODE: what happened. What to do next.``
    """


class MissingCredentialsError(UltravoxClientError):
    """AUTH_FAILED: no API key is configured."""


class AuthenticationError(UltravoxClientError):
    """AUTH_FAILED: Ultravox rejected the API key."""


class PermissionDeniedError(AuthenticationError):
    """PERMISSION_DENIED: the key is valid but may not perform the action."""


class VendorHTTPError(UltravoxClientError):
    """UPSTREAM_ERROR: Ultravox answered with an unexpected failure."""


class VendorTimeoutError(VendorHTTPError):
    """TIMEOUT: the request timed out or the connection failed."""


class RequestRejectedError(VendorHTTPError):
    """VALIDATION_ERROR: Ultravox rejected the request as malformed."""


class UnsupportedOperationError(VendorHTTPError):
    """UNSUPPORTED: Ultravox does not offer the operation to this account."""


class RateLimitError(UltravoxClientError):
    """RATE_LIMITED: the retry budget is spent."""


class NotFoundError(UltravoxClientError):
    """NOT_FOUND: no record has the supplied identifier."""


class ArgumentValidationError(ValueError):
    """VALIDATION_ERROR: a client-side argument failed a documented constraint."""


# Resolve credentials through the pluggable store (OS keyring -> .env file).
credentials.load_into_environ(["ULTRAVOX_API_KEY"])


def _retry_after_seconds(resp, default=DEFAULT_RETRY_AFTER_SECONDS):
    try:
        value = resp.headers.get("Retry-After", default)
        # Only accept a small decimal delay. Dates, URLs, and arbitrary header text
        # are not reflected to the caller.
        if not str(value).isascii() or not str(value).isdigit():
            return default
        return max(int(value), 0)
    except (TypeError, ValueError):
        return default


_SAFE_VENDOR_REASONS = {
    "invalid_request": "The request was rejected.",
    "permission_denied": "The operation is not permitted.",
    "resource_exhausted": "The service is temporarily busy.",
    "unavailable": "The service is temporarily unavailable.",
    "internal": "The service could not complete the request.",
}


def _safe_vendor_reason(resp) -> str:
    """Map a structured vendor code to an allowlisted explanation, else stay generic."""
    try:
        payload = resp.json()
        error = payload.get("error", {}) if isinstance(payload, dict) else {}
        code = error.get("code") if isinstance(error, dict) else None
        if isinstance(code, str):
            return _SAFE_VENDOR_REASONS.get(
                code.lower(), "The service rejected the request."
            )
    except (ValueError, TypeError, AttributeError):
        pass
    return "The service rejected the request."


# Top-level keys that signal a failure body even when the status is HTTP 200.
_ERROR_MARKERS = ("error", "errors")
# Fields that only a real Ultravox record or page carries. A body holding any of
# them is returned as data, even if it also has an error field.
_SUCCESS_FIELDS = frozenset(
    {
        "joinUrl",
        "callId",
        "toolId",
        "voiceId",
        "accountId",
        "results",
        "next",
        "previous",
        "total",
        "definition",
        "created",
    }
)


def _is_failure_envelope(payload) -> bool:
    """True when a 2xx JSON body is plainly a failure report, not a result.

    That is ``success: false``, or a truthy ``error``/``errors`` value with no
    ``success: true`` and none of the fields a real record or page carries.
    """
    if not isinstance(payload, dict):
        return False
    if payload.get("success") is False:
        return True
    if payload.get("success") is True:
        return False
    if not any(payload.get(key) for key in _ERROR_MARKERS):
        return False
    return not _SUCCESS_FIELDS.intersection(payload)


def _json_response(resp, method: str = "GET"):
    is_read = method.upper() in {"GET", "HEAD"}
    try:
        payload = resp.json()
    except ValueError:
        logger.warning(
            "ultravox_response_rejected",
            extra={"reason": "non_json_response", "status_code": resp.status_code},
        )
        # A write may already have happened even though the answer was unreadable,
        # so a write never gets a bare retry instruction.
        next_step = (
            ". Retry later."
            if is_read
            else "; the outcome is unknown. Check whether the operation completed before retrying."
        )
        raise VendorHTTPError(
            f"UPSTREAM_ERROR: Ultravox returned a response that is not JSON (HTTP {resp.status_code})"
            + next_step
        ) from None
    if _is_failure_envelope(payload):
        logger.warning(
            "ultravox_response_rejected",
            extra={"reason": "unsuccessful_response", "status_code": resp.status_code},
        )
        raise VendorHTTPError(
            "UPSTREAM_ERROR: Ultravox reported that the operation failed. "
            "Check the record with a read tool before retrying."
        )
    return payload


def _rate_limit_message(wait: int, retries: int) -> str:
    noun = "retry" if retries == 1 else "retries"
    return (
        f"RATE_LIMITED: Ultravox rate limit reached (HTTP 429) after {retries} automatic {noun}. "
        f"Retry after {wait} seconds."
    )


def _validate_page_size(page_size: int) -> int:
    if not 1 <= page_size <= MAX_PAGE_SIZE:
        logger.warning(
            "ultravox_list_rejected",
            extra={"reason": "page_size_out_of_range"},
        )
        raise ArgumentValidationError(
            f"VALIDATION_ERROR: page_size must be between 1 and {MAX_PAGE_SIZE}. "
            "Choose a value in that range and retry."
        )
    return page_size


class UltravoxClient:
    def __init__(self):
        api_key = os.environ.get("ULTRAVOX_API_KEY", "")
        if not api_key:
            logger.warning(
                "ultravox_client_rejected",
                extra={"reason": "missing_api_key"},
            )
            raise MissingCredentialsError(
                "AUTH_FAILED: No Ultravox API key found. "
                "Set ULTRAVOX_API_KEY or run ultravox-mcp-setup, then restart the MCP server."
            )
        self.session = requests.Session()
        self.session.headers.update(
            {
                "X-API-Key": api_key,
                "Content-Type": "application/json",
                "Accept": "application/json",
            }
        )

    def _request(self, method, path, params=None, json_body=None, _rate_retries=0):
        url = f"{BASE_URL}/{path.lstrip('/')}"
        try:
            resp = self.session.request(
                method,
                url,
                params=params,
                json=json_body,
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
        except (requests.Timeout, requests.ConnectionError):
            if method.upper() == "GET":
                message = "TIMEOUT: Ultravox request timed out or the connection failed. Check connectivity and retry."
            else:
                message = "TIMEOUT: Ultravox request timed out or the connection failed; the outcome is unknown. Check whether the operation completed before retrying."
            raise VendorTimeoutError(message) from None
        if resp.status_code == 401:
            logger.warning(
                "ultravox_request_rejected",
                extra={"reason": "invalid_api_key", "status_code": resp.status_code},
            )
            raise AuthenticationError(
                "AUTH_FAILED: Ultravox rejected the API key (HTTP 401). "
                "Re-run ultravox-mcp-setup, then restart the MCP server."
            )
        if resp.status_code == 403:
            raise PermissionDeniedError(
                "PERMISSION_DENIED: The Ultravox account lacks permission for this action (HTTP 403). "
                "Check the account and plan in Ultravox, or re-run ultravox-mcp-setup with another key."
            )
        if resp.status_code == 429 and _rate_retries < MAX_RATE_RETRIES:
            wait = _retry_after_seconds(resp)
            spent = getattr(self, "_retry_sleep_budget", 0)
            if wait > RETRY_BUDGET_SECONDS - spent:
                raise RateLimitError(_rate_limit_message(wait, _rate_retries))
            logger.warning(
                "ultravox_request_rate_limited",
                extra={"retry_after_seconds": wait},
            )
            self._retry_sleep_budget = spent + wait
            try:
                time.sleep(wait)
                return self._request(
                    method,
                    path,
                    params=params,
                    json_body=json_body,
                    _rate_retries=_rate_retries + 1,
                )
            finally:
                if _rate_retries == 0:
                    self._retry_sleep_budget = 0
        if resp.status_code == 204:
            return {"success": True}
        if not resp.ok:
            logger.warning(
                "ultravox_request_rejected",
                extra={
                    "reason": "vendor_error",
                    "status_code": resp.status_code,
                },
            )
            if resp.status_code == 404:
                raise NotFoundError(
                    "NOT_FOUND: Ultravox has no record with that identifier (HTTP 404). "
                    "Look the ID up again with list_calls or list_tools, then retry."
                )
            if resp.status_code == 429:
                raise RateLimitError(
                    _rate_limit_message(_retry_after_seconds(resp), _rate_retries)
                )
            if resp.status_code in (400, 422):
                raise RequestRejectedError(
                    f"VALIDATION_ERROR: Ultravox rejected the request (HTTP {resp.status_code}). "
                    "Check the argument values against the tool schema, then retry."
                )
            if resp.status_code in (405, 501):
                raise UnsupportedOperationError(
                    f"UNSUPPORTED: Ultravox does not offer this operation to this account (HTTP {resp.status_code}). "
                    "Choose another tool or check the account plan in Ultravox."
                )
            reason = _safe_vendor_reason(resp)
            raise VendorHTTPError(
                f"UPSTREAM_ERROR: Ultravox returned HTTP {resp.status_code}. {reason} "
                "Retry later, and check the record first if this was a write."
            )
        return _json_response(resp, method)

    def get(self, path, params=None):
        return self._request("GET", path, params=params)

    def post(self, path, body=None):
        return self._request("POST", path, json_body=body)

    def delete(self, path):
        return self._request("DELETE", path)

    # -------------------------------------------------------------------------
    # Account
    # -------------------------------------------------------------------------

    def get_account(self):
        """Return account details for the authenticated user."""
        return self.get("/accounts/me")

    # -------------------------------------------------------------------------
    # Calls
    # -------------------------------------------------------------------------

    def list_calls(self, page_size: int = DEFAULT_PAGE_SIZE, cursor: str = ""):
        """List calls with optional pagination cursor."""
        params: dict[str, object] = {"pageSize": _validate_page_size(page_size)}
        if cursor:
            params["cursor"] = cursor
        return self.get("/calls", params=params)

    def get_call(self, call_id: str):
        """Get a single call by ID."""
        return self.get(f"/calls/{_path_id(call_id, 'call_id')}")

    def create_call(
        self,
        system_prompt: str,
        voice: str = "terrence",
        temperature: float = 0.7,
        first_speaker: str = "FIRST_SPEAKER_AGENT",
        max_duration: str = "600s",
    ):
        """
        Create a new Ultravox call.

        Returns a joinUrl — use your WebSocket/SDK client to join.
        The MCP handles REST only; real-time audio is out of scope.
        """
        body = {
            "systemPrompt": system_prompt,
            "voice": voice,
            "temperature": temperature,
            "firstSpeaker": first_speaker,
            "maxDuration": max_duration,
        }
        return self.post("/calls", body=body)

    def delete_call(self, call_id: str):
        """Delete a call by ID."""
        return self.delete(f"/calls/{_path_id(call_id, 'call_id')}")

    def list_call_messages(
        self, call_id: str, page_size: int = MESSAGES_DEFAULT_PAGE_SIZE
    ):
        """List messages (transcript) for a call."""
        params = {"pageSize": _validate_page_size(page_size)}
        return self.get(
            f"/calls/{_path_id(call_id, 'call_id')}/messages", params=params
        )

    # -------------------------------------------------------------------------
    # Tools
    # -------------------------------------------------------------------------

    def list_tools(self, page_size: int = DEFAULT_PAGE_SIZE):
        """List all configured Ultravox tools."""
        params = {"pageSize": _validate_page_size(page_size)}
        return self.get("/tools", params=params)

    def get_tool(self, tool_id: str):
        """Get a single tool by ID."""
        return self.get(f"/tools/{_path_id(tool_id, 'tool_id')}")

    def create_tool(
        self,
        name: str,
        description: str,
        parameters_schema: dict,
        http_config: dict,
    ):
        """
        Create a new Ultravox tool.

        parameters_schema: JSON Schema object for the tool's parameters.
            Converted internally to Ultravox's dynamicParameters format.
        http_config: {"baseUrlPattern": "...", "httpMethod": "..."}.
            Mapped to definition.http.

        The Ultravox API requires all tool config inside a `definition`
        wrapper with a mandatory `modelToolName` field (the name the AI
        model uses when calling the tool).
        """
        validate_http_config(http_config)
        required_set = set(parameters_schema.get("required") or [])
        dynamic_params = [
            {
                "name": param_name,
                "location": "PARAMETER_LOCATION_BODY",
                "schema": param_schema,
                "required": param_name in required_set,
            }
            for param_name, param_schema in (
                parameters_schema.get("properties") or {}
            ).items()
        ]
        body: dict = {
            "name": name,
            "definition": {
                "modelToolName": name,
                "description": description,
                "http": http_config,
            },
        }
        if dynamic_params:
            body["definition"]["dynamicParameters"] = dynamic_params
        return self.post("/tools", body=body)

    def delete_tool(self, tool_id: str):
        """Delete a tool by ID."""
        return self.delete(f"/tools/{_path_id(tool_id, 'tool_id')}")

    # -------------------------------------------------------------------------
    # Voices
    # -------------------------------------------------------------------------

    def list_voices(self, page_size: int = DEFAULT_PAGE_SIZE):
        """List available Ultravox voices."""
        params = {"pageSize": _validate_page_size(page_size)}
        return self.get("/voices", params=params)


def validate_http_config(http_config):
    """Validate HTTP tool configuration before constructing a credentialed client."""
    if not isinstance(http_config, dict) or set(http_config) - {
        "baseUrlPattern",
        "httpMethod",
    }:
        raise ArgumentValidationError(
            "VALIDATION_ERROR: http_config accepts only baseUrlPattern and httpMethod. "
            "Remove the other keys and retry."
        )
    method = http_config.get("httpMethod", "")
    if not isinstance(method, str) or method not in {
        "GET",
        "POST",
        "PUT",
        "PATCH",
        "DELETE",
        "HEAD",
        "OPTIONS",
    }:
        raise ArgumentValidationError(
            "VALIDATION_ERROR: httpMethod must be GET, POST, PUT, PATCH, DELETE, HEAD, or OPTIONS. "
            "Choose one of these methods and retry."
        )
    url = http_config.get("baseUrlPattern")
    try:
        if not isinstance(url, str):
            raise ValueError("baseUrlPattern must be a string")
        validate_public_https(url)
    except ValueError:
        raise ArgumentValidationError(
            "VALIDATION_ERROR: baseUrlPattern must be a public HTTPS URL with a fixed hostname and no userinfo. "
            "Configure ULTRAVOX_ALLOWED_DESTINATION_HOSTS with trusted hosts."
        ) from None
