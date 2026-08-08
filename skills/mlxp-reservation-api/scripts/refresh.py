#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen


SKILL_NAME = "mlxp-reservation-api"
META_VERSION = "1.0.0"
SERVICE_BASE_URL = "https://mlxp.snupi-infra.snu.ac.kr:8443"
MANIFEST_URL = f"{SERVICE_BASE_URL}/skills/{SKILL_NAME}/version.json"
MAX_RESPONSE_BYTES = 1024 * 1024
_SEMVER = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_NETWORK_ERRORS = (URLError, TimeoutError, OSError)


class RefreshError(RuntimeError):
    pass


def refresh_skill(
    *,
    cache_root: Path | None = None,
    fetcher: Callable[[str], bytes] | None = None,
) -> dict[str, Any]:
    root = cache_root or _default_cache_root()
    fetch = fetcher or _fetch_url

    try:
        manifest_bytes = fetch(MANIFEST_URL)
    except _NETWORK_ERRORS as exc:
        return _load_offline_cache(root, reason=str(exc))

    manifest = _parse_manifest(manifest_bytes)
    _validate_manifest(manifest)
    version = str(manifest["version"])
    sha256 = str(manifest["sha256"])
    skill_path = root / "versions" / version / "SKILL.md"
    updated = False

    if not _matches_sha256(skill_path, sha256):
        try:
            content = fetch(str(manifest["skill_url"]))
        except _NETWORK_ERRORS as exc:
            return _load_offline_cache(root, reason=str(exc))
        _validate_skill_content(content)
        actual_sha256 = hashlib.sha256(content).hexdigest()
        if actual_sha256 != sha256:
            raise RefreshError(
                f"canonical skill SHA-256 mismatch: expected {sha256}, got {actual_sha256}"
            )
        _atomic_write(skill_path, content)
        updated = True

    state = {
        **manifest,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "skill_path": str(skill_path),
    }
    _atomic_write(root / "current.json", json.dumps(state, indent=2, sort_keys=True).encode() + b"\n")
    return _result(state, updated=updated, offline=False)


def _default_cache_root() -> Path:
    configured = os.environ.get("SNUPI_SKILL_CACHE_ROOT", "").strip()
    if configured:
        return Path(configured).expanduser()
    xdg_cache = os.environ.get("XDG_CACHE_HOME", "").strip()
    base = Path(xdg_cache).expanduser() if xdg_cache else Path.home() / ".cache"
    return base / "snupi-skills" / SKILL_NAME


def _fetch_url(url: str) -> bytes:
    _validate_trusted_url(url)
    request = Request(
        url,
        headers={
            "Accept": "application/json, text/markdown;q=0.9",
            "User-Agent": f"snupi-skill-bootstrap/{META_VERSION}",
        },
    )
    with urlopen(request, timeout=10) as response:  # noqa: S310 - URL origin is pinned above.
        _validate_trusted_url(response.geturl())
        content = response.read(MAX_RESPONSE_BYTES + 1)
    if len(content) > MAX_RESPONSE_BYTES:
        raise RefreshError("canonical skill response exceeds 1 MiB")
    return content


def _parse_manifest(content: bytes) -> dict[str, Any]:
    try:
        value = json.loads(content.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RefreshError("canonical skill manifest is not valid UTF-8 JSON") from exc
    if not isinstance(value, dict):
        raise RefreshError("canonical skill manifest must be a JSON object")
    return value


def _validate_manifest(manifest: dict[str, Any]) -> None:
    if manifest.get("schema_version") != 1:
        raise RefreshError("unsupported canonical skill manifest schema")
    if manifest.get("name") != SKILL_NAME:
        raise RefreshError("canonical skill manifest name mismatch")

    version = str(manifest.get("version", ""))
    if not _SEMVER.fullmatch(version):
        raise RefreshError("canonical skill version must use MAJOR.MINOR.PATCH")
    sha256 = str(manifest.get("sha256", ""))
    if not _SHA256.fullmatch(sha256):
        raise RefreshError("canonical skill manifest has an invalid SHA-256")

    minimum = str(manifest.get("bootstrap_min_version", ""))
    if not _SEMVER.fullmatch(minimum):
        raise RefreshError("canonical skill manifest has an invalid bootstrap_min_version")
    if _semver_tuple(minimum) > _semver_tuple(META_VERSION):
        raise RefreshError(
            f"installed bootstrap {META_VERSION} is too old; reinstall {SKILL_NAME} from SNU-PI/snupi-skills"
        )

    if manifest.get("service_base_url") != SERVICE_BASE_URL:
        raise RefreshError("canonical skill service origin mismatch")
    expected_skill_url = f"{SERVICE_BASE_URL}/skills/{SKILL_NAME}/versions/{version}/SKILL.md"
    if manifest.get("skill_url") != expected_skill_url:
        raise RefreshError("canonical skill URL mismatch")
    _validate_trusted_url(expected_skill_url)


def _validate_trusted_url(url: str) -> None:
    parsed = urlparse(url)
    expected = urlparse(SERVICE_BASE_URL)
    if parsed.scheme != "https" or parsed.netloc != expected.netloc:
        raise RefreshError(f"refusing untrusted skill URL: {url}")
    if parsed.query or parsed.fragment:
        raise RefreshError(f"skill URL must not contain query or fragment: {url}")
    allowed_prefix = f"/skills/{SKILL_NAME}/"
    if not parsed.path.startswith(allowed_prefix):
        raise RefreshError(f"skill URL is outside the canonical path: {url}")


def _validate_skill_content(content: bytes) -> None:
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise RefreshError("canonical skill is not UTF-8") from exc
    if not text.startswith("---\n") or f"name: {SKILL_NAME}\n" not in text[:2048]:
        raise RefreshError("canonical skill is missing the expected frontmatter")


def _load_offline_cache(root: Path, *, reason: str) -> dict[str, Any]:
    state_path = root / "current.json"
    try:
        state = _parse_manifest(state_path.read_bytes())
        _validate_manifest(state)
        skill_path = root / "versions" / str(state["version"]) / "SKILL.md"
        if not _matches_sha256(skill_path, str(state["sha256"])):
            raise RefreshError("cached canonical skill failed SHA-256 validation")
    except (OSError, RefreshError) as exc:
        raise RefreshError(
            f"canonical skill service is unavailable and no verified cache exists: {reason}"
        ) from exc
    print(
        f"warning: canonical skill service unavailable; using verified cached version {state['version']}",
        file=sys.stderr,
    )
    state = {**state, "skill_path": str(skill_path)}
    return _result(state, updated=False, offline=True)


def _matches_sha256(path: Path, expected: str) -> bool:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest() == expected
    except OSError:
        return False


def _atomic_write(path: Path, content: bytes) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    file_descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        os.fchmod(file_descriptor, 0o600)
        with os.fdopen(file_descriptor, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_name, path)
    except BaseException:
        try:
            os.close(file_descriptor)
        except OSError:
            pass
        try:
            os.unlink(temporary_name)
        except OSError:
            pass
        raise


def _semver_tuple(value: str) -> tuple[int, int, int]:
    major, minor, patch = value.split(".")
    return int(major), int(minor), int(patch)


def _result(state: dict[str, Any], *, updated: bool, offline: bool) -> dict[str, Any]:
    return {
        "name": SKILL_NAME,
        "version": str(state["version"]),
        "sha256": str(state["sha256"]),
        "skill_path": str(state["skill_path"]),
        "updated": updated,
        "offline": offline,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Refresh the canonical SNUPI MLXP reservation skill")
    parser.add_argument("--cache-root", type=Path, default=None)
    args = parser.parse_args()
    try:
        result = refresh_skill(cache_root=args.cache_root)
    except RefreshError as exc:
        parser.exit(1, f"skill refresh failed: {exc}\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
