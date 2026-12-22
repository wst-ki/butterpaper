#!/usr/bin/env python3
"""Loopback-only Zotero Local API v3 write helpers (collection creation & local auth)."""
from __future__ import annotations

import http.client
import json
import os
import re
import sys
import tempfile
import urllib.parse
from collections import defaultdict
from pathlib import Path

from butterpaper.zotero_audit import paged

DEFAULT_API_BASE = "http://127.0.0.1:23119/api/"
APP_NAME = "Butterpaper"
_TOKEN_RE = re.compile(r"^[A-Za-z0-9]{32}$")
_SERVER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,96}$")
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost"}


def default_auth_file() -> Path:
    override = os.environ.get("BUTTERPAPER_ZOTERO_AUTH_FILE")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".config" / "butterpaper" / "zotero-local-auth.json"


def _parse_loopback_api_base(api_base: str) -> tuple[str, int, str]:
    parsed = urllib.parse.urlparse(api_base.strip())
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    if scheme != "http" or host not in _LOOPBACK_HOSTS:
        raise ValueError(
            f"Refusing non-loopback Zotero Local API URL: {api_base!r}. "
            "Only http://127.0.0.1:<port>/api/ or http://localhost:<port>/api/ are allowed."
        )
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError(f"Unsupported URL components in Zotero Local API URL: {api_base!r}")
    port = parsed.port or 23119
    if not (1 <= port <= 65535):
        raise ValueError(f"Invalid port in Zotero Local API URL: {port}")
    path = parsed.path or "/api/"
    if not path.startswith("/"):
        path = "/" + path
    if not path.endswith("/"):
        path += "/"
    return host, port, path


def _load_auth_store(auth_file: Path) -> dict[str, str]:
    if not auth_file.is_file():
        return {}
    try:
        raw = json.loads(auth_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    out: dict[str, str] = {}
    for k, v in raw.items():
        if isinstance(k, str) and isinstance(v, str) and _TOKEN_RE.fullmatch(v):
            out[k] = v
    return out


def _save_auth_store(auth_file: Path, data: dict[str, str]) -> None:
    auth_file.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(auth_file.parent, 0o700)
    except OSError:
        pass
    fd, tmp_name = tempfile.mkstemp(prefix=".zotero-auth-", suffix=".tmp", dir=str(auth_file.parent))
    tmp_path = Path(tmp_name)
    try:
        try:
            os.chmod(tmp_path, 0o600)
        except OSError:
            pass
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        tmp_path.replace(auth_file)
        try:
            os.chmod(auth_file, 0o600)
        except OSError:
            pass
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _redact(text: str, token: str | None) -> str:
    if token and token in text:
        return text.replace(token, "[redacted]")
    return text


def _http_request(
    host: str,
    port: int,
    method: str,
    path: str,
    *,
    headers: dict[str, str],
    body: bytes | None = None,
    timeout: int = 30,
) -> tuple[int, dict[str, str], str]:
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", errors="replace")
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, resp_headers, raw
    finally:
        conn.close()


class ZoteroLocalClient:
    """Loopback-only Zotero Local API v3 client supporting desktop grant authorization."""

    def __init__(
        self,
        api_base: str = DEFAULT_API_BASE,
        *,
        auth_file: Path | None = None,
        app_name: str = APP_NAME,
    ) -> None:
        self.api_base = api_base
        self.host, self.port, self.base_path = _parse_loopback_api_base(api_base)
        self.auth_file = (auth_file or default_auth_file()).expanduser()
        self.app_name = app_name
        self.server_id: str | None = None
        self.version: str | None = None
        self._token: str | None = None
        self._remembered = False
        self._single_use = False

    def _slot_key(self) -> str:
        if not self.server_id:
            raise ValueError("Not connected to a local Zotero instance.")
        return f"{self.host}:{self.port}:{self.server_id}"

    def _api_path(self, rel: str) -> str:
        clean = rel.lstrip("/")
        if any(bad in clean for bad in ("..", "?", "#", "\\", "\r", "\n")):
            raise ValueError(f"Unsafe Zotero API path: {rel!r}")
        return self.base_path + clean

    def connect(self, timeout: int = 15) -> str:
        try:
            status, headers, raw = _http_request(
                self.host,
                self.port,
                "GET",
                self.base_path,
                headers={"Zotero-API-Version": "3"},
                timeout=timeout,
            )
        except (OSError, http.client.HTTPException) as error:
            raise ValueError(
                f"Could not reach Zotero Local API at {self.api_base}: {error}. "
                "Ensure Zotero is running with Local API enabled."
            ) from error
        if not (200 <= status < 300):
            raise ValueError(f"Zotero Local API returned HTTP {status}: {raw[:200]}")
        sid = headers.get("zotero-server-id", "").strip()
        if not sid or not _SERVER_ID_RE.fullmatch(sid):
            raise ValueError(
                "Zotero Local API did not return a valid Zotero-Server-ID header "
                "(requires Zotero with Local Write API v3 support)."
            )
        if self.server_id and self.server_id != sid:
            raise ValueError("Zotero instance changed during operation (Zotero-Server-ID mismatch).")
        self.server_id = sid
        self.version = headers.get("x-zotero-version", "").strip() or None
        return sid

    def _load_saved_grant(self) -> bool:
        if self._token:
            return True
        store = _load_auth_store(self.auth_file)
        saved = store.get(self._slot_key())
        if saved:
            self._token = saved
            self._remembered = True
            self._single_use = False
            return True
        return False

    def forget_saved_grant(self, *, all_servers: bool = False) -> bool:
        self._token = None
        self._remembered = False
        self._single_use = False
        if not self.auth_file.is_file():
            return False
        store = _load_auth_store(self.auth_file)
        if all_servers:
            removed = bool(store)
            _save_auth_store(self.auth_file, {})
            return removed
        slot = self._slot_key()
        if slot not in store:
            return False
        store.pop(slot, None)
        _save_auth_store(self.auth_file, store)
        return True

    def authorize(self, *, timeout: int = 120) -> None:
        if not self.server_id:
            self.connect()
        print(
            f"Waiting for approval of '{self.app_name}' in Zotero desktop dialog...",
            file=sys.stderr,
            flush=True,
        )
        body = json.dumps({"appName": self.app_name}, ensure_ascii=False).encode("utf-8")
        try:
            status, headers, raw = _http_request(
                self.host,
                self.port,
                "POST",
                self._api_path("local/authorize"),
                headers={
                    "Zotero-API-Version": "3",
                    "Zotero-Server-ID": self.server_id or "",
                    "Content-Type": "application/json",
                },
                body=body,
                timeout=timeout,
            )
        except (OSError, http.client.HTTPException) as error:
            raise ValueError(
                f"Authorization request to Zotero failed or timed out: {error}"
            ) from error
        sid = headers.get("zotero-server-id", "").strip()
        if sid and sid != self.server_id:
            raise ValueError("Zotero instance changed during authorization.")
        if status == 403:
            raise ValueError("Authorization was denied in Zotero desktop dialog.")
        if not (200 <= status < 300):
            raise ValueError(f"Zotero local authorization failed (HTTP {status}): {raw[:240]}")
        try:
            reply = json.loads(raw)
        except json.JSONDecodeError as error:
            raise ValueError("Zotero authorization endpoint did not return valid JSON.") from error
        token = reply.get("key") if isinstance(reply, dict) else None
        if not isinstance(token, str) or not _TOKEN_RE.fullmatch(token):
            raise ValueError("Zotero did not issue a valid 32-character local API key.")
        self._token = token
        self._single_use = reply.get("remember") is not True
        if not self._single_use:
            store = _load_auth_store(self.auth_file)
            store[self._slot_key()] = token
            _save_auth_store(self.auth_file, store)
            self._remembered = True
        else:
            self._remembered = False

    def write_json(
        self,
        method: str,
        rel_path: str,
        payload: list | dict,
        *,
        auth_timeout: int = 120,
        timeout: int = 30,
    ) -> dict:
        if method not in {"POST", "PATCH"}:
            raise ValueError(f"Unsupported write method: {method!r}")
        if not self.server_id:
            self.connect()
        if not self._load_saved_grant():
            self.authorize(timeout=auth_timeout)
        used_token = self._token
        was_remembered = self._remembered
        if self._single_use:
            self._token = None
            self._single_use = False
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        try:
            status, headers, raw = _http_request(
                self.host,
                self.port,
                method,
                self._api_path(rel_path),
                headers={
                    "Zotero-API-Version": "3",
                    "Zotero-Server-ID": self.server_id or "",
                    "Zotero-API-Key": used_token or "",
                    "Content-Type": "application/json",
                },
                body=body,
                timeout=timeout,
            )
        except (OSError, http.client.HTTPException) as error:
            raise ValueError(
                _redact(
                    f"Zotero write request failed: {error}. Check Zotero state before retrying.",
                    used_token,
                )
            ) from error
        sid = headers.get("zotero-server-id", "").strip()
        if sid and sid != self.server_id:
            raise ValueError("Zotero instance changed during write request.")
        if not (200 <= status < 300):
            if status == 401 and was_remembered:
                self.forget_saved_grant()
            hints = {
                401: "Local API authorization expired or was revoked (saved grant cleared). Re-run to authorize.",
                403: "Write rejected by Zotero (permission denied).",
                412: "Version or instance conflict (HTTP 412). Refresh and retry.",
                428: "Missing write precondition (HTTP 428).",
                429: "Zotero rate limit hit (HTTP 429). Wait briefly and retry.",
            }
            detail = hints.get(status, _redact(raw[:300], used_token))
            raise ValueError(f"Zotero Local API write failed (HTTP {status}): {detail}")
        if not raw.strip():
            return {}
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as error:
            raise ValueError("Zotero write endpoint returned non-JSON response.") from error
        return data if isinstance(data, dict) else {"result": data}

    def auth_status(self) -> dict[str, object]:
        self.connect()
        store = _load_auth_store(self.auth_file)
        return {
            "api_base": self.api_base,
            "zotero_version": self.version,
            "server_id": self.server_id,
            "has_saved_grant": self._slot_key() in store,
            "auth_file": str(self.auth_file),
        }


def parse_collection_path(raw_path: str) -> list[str]:
    """Validate and split a `Parent/Child` Zotero collection path into clean segments."""
    if not isinstance(raw_path, str):
        raise ValueError("Collection path must be a string.")
    text = raw_path.strip()
    if not text:
        raise ValueError("Collection path cannot be empty.")
    if text.startswith("/") or text.endswith("/"):
        raise ValueError(f"Collection path must not start or end with '/': {raw_path!r}")
    parts = text.split("/")
    segments: list[str] = []
    for part in parts:
        seg = part.strip()
        if not seg:
            raise ValueError(f"Collection path contains an empty segment: {raw_path!r}")
        if seg in {".", ".."}:
            raise ValueError(f"Collection path must not contain '.' or '..': {raw_path!r}")
        segments.append(seg)
    return segments


def _build_collection_index(collections: list[dict]) -> tuple[dict[str, list[dict]], dict[str, str]]:
    by_key: dict[str, dict] = {}
    for col in collections:
        data = col.get("data") or {}
        if data.get("deleted"):
            continue
        key = str(col.get("key") or data.get("key") or "").strip()
        if key:
            by_key[key] = data

    by_path: dict[str, list[dict]] = defaultdict(list)
    path_by_key: dict[str, str] = {}
    for key, data in by_key.items():
        names = [str(data.get("name") or "").strip()]
        seen: set[str] = {key}
        parent = data.get("parentCollection")
        valid = True
        while parent:
            pkey = str(parent)
            if pkey in seen or pkey not in by_key:
                valid = False
                break
            seen.add(pkey)
            pdata = by_key[pkey]
            names.insert(0, str(pdata.get("name") or "").strip())
            parent = pdata.get("parentCollection")
        if valid and all(names):
            full = "/".join(names)
            path_by_key[key] = full
            by_path[full].append(
                {
                    "key": key,
                    "path": full,
                    "name": str(data.get("name") or "").strip(),
                    "parent_key": str(data["parentCollection"]) if data.get("parentCollection") else None,
                }
            )
    return dict(by_path), path_by_key


def list_collections(api_base: str = DEFAULT_API_BASE, *, filter_text: str = "") -> list[dict[str, object]]:
    """Read-only listing of personal Zotero collections with optional substring filter."""
    _parse_loopback_api_base(api_base)
    records = paged(api_base, "users/0/collections", format="json")
    by_path, _ = _build_collection_index(records)
    needle = filter_text.strip().casefold()
    rows: list[dict[str, object]] = []
    for path, items in by_path.items():
        if needle and needle not in path.casefold():
            continue
        rows.extend(items)
    rows.sort(key=lambda r: (str(r["path"]).casefold(), str(r["key"])))
    return rows


def _extract_created_key(resp: dict, seg_path: str) -> str:
    failed = resp.get("failed")
    if failed:
        raise ValueError(f"Zotero failed to create collection '{seg_path}': {json.dumps(failed, ensure_ascii=False)}")
    successful = resp.get("successful")
    if isinstance(successful, dict):
        zero = successful.get("0")
        if isinstance(zero, dict) and zero.get("key"):
            return str(zero["key"])
        if isinstance(zero, dict) and isinstance(zero.get("data"), dict) and zero["data"].get("key"):
            return str(zero["data"]["key"])
    success = resp.get("success")
    if isinstance(success, dict) and success.get("0"):
        return str(success["0"])
    raise ValueError(f"Unexpected Zotero collection creation response for '{seg_path}': {resp}")


def create_collection_path(
    api_base: str,
    raw_path: str,
    *,
    parents: bool = False,
    dry_run: bool = False,
    auth_timeout: int = 120,
    auth_file: Path | None = None,
) -> dict[str, object]:
    """Idempotently create a Zotero collection (and optional missing ancestors via --parents)."""
    _parse_loopback_api_base(api_base)
    segments = parse_collection_path(raw_path)
    normalized_path = "/".join(segments)

    records = paged(api_base, "users/0/collections", format="json")
    by_path, _ = _build_collection_index(records)

    # Reject ambiguity on any referenced prefix
    prefixes = ["/".join(segments[:i]) for i in range(1, len(segments) + 1)]
    for pref in prefixes:
        matches = by_path.get(pref, [])
        if len(matches) > 1:
            keys = ", ".join(str(m["key"]) for m in matches)
            raise ValueError(
                f"Ambiguous existing Zotero collection path '{pref}' (matches keys: {keys})."
            )

    existing_target = by_path.get(normalized_path, [])
    if len(existing_target) == 1:
        hit = existing_target[0]
        return {
            "status": "already_exists",
            "path": normalized_path,
            "key": hit["key"],
            "parent_key": hit["parent_key"],
            "created": [],
        }

    existing_parent_path = ""
    existing_parent_key: str | None = None
    existing_depth = 0
    for idx, pref in enumerate(prefixes[:-1], start=1):
        matches = by_path.get(pref, [])
        if len(matches) == 1:
            existing_parent_path = pref
            existing_parent_key = str(matches[0]["key"])
            existing_depth = idx
        else:
            break

    missing_segments = segments[existing_depth:]
    would_create = ["/".join(segments[: existing_depth + i + 1]) for i in range(len(missing_segments))]

    if len(missing_segments) > 1 and not parents:
        missing_parent = "/".join(segments[:-1])
        raise ValueError(
            f"Parent collection '{missing_parent}' does not exist. "
            "Pass --parents to create missing parent collections."
        )

    if dry_run:
        return {
            "status": "dry_run",
            "path": normalized_path,
            "existing_parent": existing_parent_path or None,
            "existing_parent_key": existing_parent_key,
            "would_create": would_create,
        }

    client = ZoteroLocalClient(api_base, auth_file=auth_file)
    client.connect()

    parent_key = existing_parent_key
    created_records: list[dict[str, object]] = []
    for idx, seg in enumerate(missing_segments):
        seg_path = would_create[idx]
        payload = [
            {
                "name": seg,
                "parentCollection": parent_key if parent_key else False,
            }
        ]
        resp = client.write_json(
            "POST",
            "users/0/collections",
            payload,
            auth_timeout=auth_timeout,
        )
        new_key = _extract_created_key(resp, seg_path)
        created_records.append(
            {
                "path": seg_path,
                "name": seg,
                "key": new_key,
                "parent_key": parent_key,
            }
        )
        parent_key = new_key

    final_parent_key = created_records[-1]["parent_key"] if created_records else existing_parent_key
    return {
        "status": "created",
        "path": normalized_path,
        "key": parent_key,
        "parent_key": final_parent_key,
        "created": created_records,
        "zotero_version": client.version,
    }
