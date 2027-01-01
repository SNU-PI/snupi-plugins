#!/usr/bin/env python3
"""저자 기기에서만 실행하는 Paper Hub 스냅샷 동기화."""

import argparse
import contextlib
import copy
import errno
import fcntl
import fnmatch
import getpass
import hashlib
import json
import os
import plistlib
import re
import secrets
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import warnings
from pathlib import Path
from urllib.parse import urlsplit

try:
    import tomllib
except ImportError:  # Python 3.10
    import runpy

    tomllib = runpy.run_path(str(Path(__file__).resolve().with_name("_paperhub_toml.py")))["tomllib"]

CONFIG = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "paperhub"
TOKEN_FILE = CONFIG / "token"
CACHE = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "paperhub"
SCRIPT = Path(__file__).resolve()
API_VERSION = "paperhub.cli.v1"
OVERLEAF_SETTINGS_URL = "https://www.overleaf.com/user/settings"
PROG_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}(?: [a-z][a-z0-9_-]{0,31}){0,2}$")
SLUG = r"[a-z0-9][a-z0-9-]{2,62}"
HEARTBEAT_STATES = ("ok", "overleaf-auth", "push-failed", "timer-paused")
HEARTBEAT_WARN = "경고: Hub 동기화 상태 보고(sync-heartbeat)를 건너뛰었습니다."
# Known token prefixes count only as a whole token: no token character before the prefix and at
# least 16 token characters after it, so words such as "task-specific" do not match (§3.2 (b)).
TOKEN_SHAPE = re.compile(rb"(?<![A-Za-z0-9_-])(?:olp_|ghp_|github_pat_|gho_|ghs_|sk-|mk_|phub_pat_)[A-Za-z0-9_-]{16,}")
CLAIM_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_])phc_[A-Za-z2-7]{20}(?![A-Za-z0-9_])", re.IGNORECASE)
IGNORED_VARIABLES = ("OVERLEAF_GIT_TOKEN", "OVERLEAF_API", "PAPERHUB_TOKEN", "PAPERHUB_API_KEY", "PAPERHUB_PAT")
PROXY_VARIABLES = (
    "https_proxy",
    "HTTPS_PROXY",
    "http_proxy",
    "HTTP_PROXY",
    "all_proxy",
    "ALL_PROXY",
    "no_proxy",
    "NO_PROXY",
)
EXCLUDES = ["*.aux", "*.log", "*.synctex.gz", "*.fls", "*.fdb_latexmk", "*.out", ".DS_Store"]
OVERLEAF_CONVENTION_PATH = "paper/overleaf"
OVERLEAF_FALLBACK_PATH = "overleaf"
OVERLEAF_CONVENTION_PATHS = (OVERLEAF_CONVENTION_PATH, OVERLEAF_FALLBACK_PATH)
MANIFEST_CANDIDATES = (
    ".paperhub.toml",
    "paper/overleaf/.paperhub.toml",
    "paper/overleaf/paperhub.toml",
    "overleaf/.paperhub.toml",
    "overleaf/paperhub.toml",
)
PROTECTED_OVERLEAF_MANIFESTS = (
    b"paper/overleaf/.paperhub.toml",
    b"paper/overleaf/paperhub.toml",
    b"overleaf/.paperhub.toml",
    b"overleaf/paperhub.toml",
)


def overleaf_manifest_dir(rel_manifest):
    for prefix in OVERLEAF_CONVENTION_PATHS:
        if rel_manifest.startswith(prefix + "/"):
            return prefix
    return None


DEFAULT_SYNC_CLI_CODES = {
    1: "unexpected_error",
    2: "validation_error",
    3: "auth_required",
    4: "not_linked_repo",
    5: "sync_conflict",
    6: "transient_unavailable",
    7: "forbidden",
}


def get_base_prog():
    raw = " ".join((os.environ.get("PAPERHUB_PROG") or "").strip().split())
    if (
        raw
        and PROG_RE.fullmatch(raw)
        and TOKEN_SHAPE.search(raw.encode("utf-8")) is None
        and CLAIM_TOKEN_RE.search(raw) is None
    ):
        return raw
    return "paperhub"


def base_prog_argv():
    return tuple(get_base_prog().split(" "))


def format_static_cmds(templates):
    prefix = base_prog_argv()
    return [" ".join((*prefix, *tpl)) for tpl in templates]


def missing_overleaf_token_message():
    cmd_prefix = get_base_prog()
    return (
        "Overleaf Git 토큰이 설정되지 않았습니다.\n"
        f"1. 브라우저에서 {OVERLEAF_SETTINGS_URL} (Account Settings → Git Integration → Create Token) 를 열어 "
        "토큰을 발급하세요.\n"
        "2. 토큰을 절대 채팅창에 붙여 넣거나 환경 변수(OVERLEAF_GIT_TOKEN)로 export 하지 마세요.\n"
        f"3. 로컬 터미널에서 직접 실행해 저장하세요: ! {cmd_prefix} sync token set (또는 ! paperhub_sync.py token set)"
    )


def validate_no_secret_path(raw_value, label):
    text = str(raw_value or "")
    raw_bytes = text.encode("utf-8", errors="replace")
    if (
        not text
        or "\x00" in text
        or "phub_pat_" in text.lower()
        or "olp_" in text.lower()
        or TOKEN_SHAPE.search(raw_bytes) is not None
        or CLAIM_TOKEN_RE.search(text) is not None
    ):
        raise Failure(
            2,
            f"{label}에는 토큰 값이 아니라 안전한 파일시스템 경로만 지정해야 합니다.",
            cli_code="validation_error",
        )
    return Path(text)


def resolve_sync_config_dir(explicit=None):
    if explicit is not None:
        return validate_no_secret_path(explicit, "--config-dir")
    env_dir = os.environ.get("PAPERHUB_CONFIG_DIR")
    if env_dir:
        return validate_no_secret_path(env_dir, "PAPERHUB_CONFIG_DIR")
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "paperhub"


def resolve_sync_token_file(cfg_dir, explicit=None):
    if explicit is not None:
        return validate_no_secret_path(explicit, "--token-file")
    env_tok = os.environ.get("PAPERHUB_TOKEN_FILE")
    if env_tok:
        return validate_no_secret_path(env_tok, "PAPERHUB_TOKEN_FILE")
    return cfg_dir / "token"


class Failure(Exception):
    def __init__(
        self,
        code=3,
        message="설정, 파일 권한과 저장소 접근 권한을 확인하세요.",
        *,
        cli_code=None,
        remediation=None,
    ):
        super().__init__(message)
        self.code = code
        self.exit_code = code
        self.message = message
        self.cli_code = cli_code or DEFAULT_SYNC_CLI_CODES.get(code, "sync_error")
        self.remediation = remediation


def expect(condition, code=3, message="설정, 파일 권한과 저장소 접근 권한을 확인하세요.", *, cli_code=None):
    if not condition:
        raise Failure(code, message, cli_code=cli_code)


def _open_dir_nofollow(path, *, create=False, mode=0o700):
    """Pin each component before descending, including when creating a missing directory."""
    path = Path(path)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    cur_fd = os.open(path.anchor or ".", flags)
    try:
        for part in path.parts:
            if part == path.anchor:
                continue
            try:
                child = os.open(part, flags, dir_fd=cur_fd)
            except FileNotFoundError:
                if not create:
                    raise
                with contextlib.suppress(FileExistsError):
                    os.mkdir(part, mode, dir_fd=cur_fd)
                child = os.open(part, flags, dir_fd=cur_fd)
            os.close(cur_fd)
            cur_fd = child
        return cur_fd
    except BaseException:
        os.close(cur_fd)
        raise


def private_read(path):
    path = Path(path)
    parent = _open_dir_nofollow(path.parent)
    try:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=parent)
    finally:
        os.close(parent)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        expect(stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600 and info.st_uid == os.getuid())
        data = stream.read(65537)
        expect(len(data) <= 65536)
        return data


def leaks(data, values, text=True):
    """Exact match on the token values in use (§3.2 (a)); token-shaped prefixes in text (§3.2 (b))."""
    if any(value in data for value in values):
        return True
    return text and b"\0" not in data[:8000] and TOKEN_SHAPE.search(data) is not None


def write_file(path, data):
    expect(not path.is_symlink())
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        try:
            tmp.write(data)
            tmp.flush()
            Path(tmp.name).replace(path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def _parse_kv_bytes(raw_bytes):
    values = {}
    for raw_line in raw_bytes.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(b"#") or b"=" not in line:
            continue
        key, val = line.split(b"=", 1)
        key = key.strip()
        if key.startswith(b"export ") and len(key) > 7:
            key = key[7:].strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in (ord('"'), ord("'")):
            val = val[1:-1]
        values[key] = val
    return values


def token_from(path):
    values = _parse_kv_bytes(private_read(path))
    value = values.get(b"OVERLEAF_GIT_TOKEN") or values.get(b"OVERLEAF_API")
    expect(value and all(32 < char < 127 for char in value))
    return value


def inspect_overleaf_token(repo=None):
    """Checks Overleaf Git token availability & 0600 hygiene without storing or printing secret values."""
    age_warning = False
    issued = CONFIG / "issued"
    if issued.exists() and not issued.is_symlink():
        with contextlib.suppress(Failure, OSError, ValueError):
            age_warning = (time.time() - int(private_read(issued))) >= 335 * 86400

    creds_path = CONFIG / "credentials.env"
    try:
        st = os.lstat(creds_path)
    except FileNotFoundError:
        st = None
    if st is not None:
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            return {
                "configured": False,
                "source": "credentials.env",
                "mode_0600": False,
                "gitignored": None,
                "age_warning": age_warning,
                "settings_url": OVERLEAF_SETTINGS_URL,
                "reason": "symlink",
            }
        mode_ok = stat.S_IMODE(st.st_mode) == 0o600 and st.st_uid == os.getuid()
        if not mode_ok:
            return {
                "configured": False,
                "source": "credentials.env",
                "mode_0600": False,
                "gitignored": None,
                "age_warning": age_warning,
                "settings_url": OVERLEAF_SETTINGS_URL,
                "reason": "bad_permissions",
            }
        try:
            values = _parse_kv_bytes(private_read(creds_path))
            val = values.get(b"OVERLEAF_GIT_TOKEN") or values.get(b"OVERLEAF_API")
            has_valid = bool(val and all(32 < c < 127 for c in val))
            del values, val
        except (Failure, OSError):
            has_valid = False
        return {
            "configured": has_valid,
            "source": "credentials.env",
            "mode_0600": True,
            "gitignored": None,
            "age_warning": age_warning,
            "settings_url": OVERLEAF_SETTINGS_URL,
            "reason": "ok" if has_valid else "empty_token",
        }

    if repo is not None:
        env_path = Path(repo) / ".env"
        try:
            env_st = os.lstat(env_path)
        except FileNotFoundError:
            env_st = None
        if env_st is not None:
            if stat.S_ISLNK(env_st.st_mode) or not stat.S_ISREG(env_st.st_mode):
                return {
                    "configured": False,
                    "source": ".env",
                    "mode_0600": False,
                    "gitignored": None,
                    "age_warning": age_warning,
                    "settings_url": OVERLEAF_SETTINGS_URL,
                    "reason": "symlink",
                }
            mode_ok = stat.S_IMODE(env_st.st_mode) == 0o600 and env_st.st_uid == os.getuid()
            is_git = git(repo, "rev-parse", "--is-inside-work-tree", check=False).returncode == 0
            gitignored = None
            if is_git:
                tracked = bool(out(repo, "ls-files", "--", ".env", check=False))
                ignored = git(repo, "check-ignore", "-q", "--", ".env", check=False).returncode == 0
                gitignored = (not tracked) and ignored
            if not mode_ok:
                return {
                    "configured": False,
                    "source": ".env",
                    "mode_0600": False,
                    "gitignored": gitignored,
                    "age_warning": age_warning,
                    "settings_url": OVERLEAF_SETTINGS_URL,
                    "reason": "bad_permissions",
                }
            if gitignored is not True:
                return {
                    "configured": False,
                    "source": ".env",
                    "mode_0600": True,
                    "gitignored": gitignored,
                    "age_warning": age_warning,
                    "settings_url": OVERLEAF_SETTINGS_URL,
                    "reason": "not_gitignored",
                }
            try:
                values = _parse_kv_bytes(private_read(env_path))
                val = values.get(b"OVERLEAF_GIT_TOKEN") or values.get(b"OVERLEAF_API")
                has_valid = bool(val and all(32 < c < 127 for c in val))
                del values, val
            except (Failure, OSError):
                has_valid = False
            if has_valid:
                return {
                    "configured": True,
                    "source": ".env",
                    "mode_0600": True,
                    "gitignored": gitignored,
                    "age_warning": age_warning,
                    "settings_url": OVERLEAF_SETTINGS_URL,
                    "reason": "ok",
                }

    return {
        "configured": False,
        "source": None,
        "mode_0600": False,
        "gitignored": None,
        "age_warning": age_warning,
        "settings_url": OVERLEAF_SETTINGS_URL,
        "reason": "missing",
    }


def _write_credential(dir_fd, name, data):
    try:
        target = os.lstat(name, dir_fd=dir_fd)
    except FileNotFoundError:
        pass
    else:
        expect(stat.S_ISREG(target.st_mode))
    tmp = ".paperhub-tmp-" + secrets.token_hex(12)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open(tmp, flags, 0o600, dir_fd=dir_fd)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fchmod(fd, 0o600)
        os.replace(tmp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp, dir_fd=dir_fd)
        raise


def save_token(*, non_interactive=False):
    if non_interactive or not sys.stdin.isatty():
        raise Failure(
            3,
            missing_overleaf_token_message(),
            cli_code="overleaf_token_missing",
            remediation=(("sync", "token", "set"), ("sync", "token", "check", "--repo", ".", "--json")),
        )
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        token = getpass.getpass("Overleaf token (숨김 입력): ").encode()
    expect(token and all(32 < c < 127 for c in token))
    try:
        dir_fd = _open_dir_nofollow(CONFIG, create=True)
        try:
            _write_credential(dir_fd, "credentials.env", b"OVERLEAF_GIT_TOKEN=" + token + b"\n")
            _write_credential(dir_fd, "issued", str(int(time.time())).encode())
        finally:
            os.close(dir_fd)
    except OSError:
        raise Failure(3, "설정 디렉터리와 자격 증명 파일의 경로 및 권한을 확인하세요.") from None
    return {"configured": True, "source": "credentials.env", "mode_0600": True}


def git_env(org=False):
    """Environment for every git child.

    Local and Overleaf operations ignore the user's global and system config. Operations on the
    organisation remote (org=True) run in the helper's own temporary repository and keep the
    user's HOME, global/system config and SSH agent, so their usual credential helper or SSH key
    works; the command-line overrides in git() still disable hooks and fsmonitor.
    """
    names = ("HOME", "PATH", "XDG_CONFIG_HOME", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR", "SSL_CERT_FILE")
    names += PROXY_VARIABLES + (("SSH_AUTH_SOCK",) if org else ())
    env = {k: os.environ[k] for k in names if k in os.environ}
    if env.get("SSL_CERT_FILE"):
        env["GIT_SSL_CAINFO"] = env["SSL_CERT_FILE"]
    if not org:
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    env.update(
        GIT_TERMINAL_PROMPT="0",
        GIT_OPTIONAL_LOCKS="0",
        GIT_ALLOW_PROTOCOL="https:ssh:file" if org else "https:file",
        LC_ALL="C",
        GIT_NO_REPLACE_OBJECTS="1",
        GIT_LITERAL_PATHSPECS="1",
        GIT_CONFIG_COUNT="1",
        GIT_CONFIG_KEY_0="core.hooksPath",
        GIT_CONFIG_VALUE_0=os.devnull,
        GIT_ATTR_NOSYSTEM="1",
    )
    return env


def git(repo, *args, data=None, env=None, check=True, code=3, org=False):
    env = dict(env or {})
    ticket = None
    if "GIT_ASKPASS" in env:
        # One-time ticket: _askpass answers only while this git child runs (see askpass()).
        value = os.urandom(32).hex()
        ticket = Path(env["GIT_ASKPASS"]).parent / ("ticket-" + os.urandom(8).hex())
        fd = os.open(ticket, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(value.encode())
        env["PAPERHUB_ASKPASS_TICKET"] = str(ticket)
        env["PAPERHUB_ASKPASS_TICKET_SHA256"] = hashlib.sha256(value.encode()).hexdigest()
    try:
        result = subprocess.run(
            [
                "git",
                "-c",
                "core.fsmonitor=false",
                "-c",
                "core.hooksPath=/dev/null",
                "-c",
                "http.followRedirects=false",
                "-c",
                "gc.auto=0",
                "-c",
                "maintenance.auto=false",
                "-C",
                repo,
                *args,
            ],
            input=data or b"",
            capture_output=True,
            env=git_env(org) | env,
            timeout=300,
        )
    finally:
        if ticket:
            ticket.unlink(missing_ok=True)
    if check and result.returncode:
        raise Failure(code)
    return result


def out(repo, *args, **kwargs):
    return git(repo, *args, **kwargs).stdout.strip()


def origin(repo):
    url = out(repo, "config", "--local", "--get", "remote.origin.url").decode()
    if Path(url).is_absolute():
        return str(Path(url).resolve(strict=True))
    expect(not re.search(r"[\s\\\x00-\x1f]", url))
    host = urlsplit(setting("PAPERHUB_GITHUB_ORIGIN", "github_origin")).hostname
    # An SSH remote uses the user's own key and agent for the organisation forge.
    scp = re.fullmatch(r"git@([A-Za-z0-9.-]+):([\w.-]+/[\w.-]+)", url)
    if scp:
        expect(host and scp[1].casefold() == host.casefold() and not scp[2].startswith("-"))
        return url
    parsed = urlsplit(url)
    if parsed.scheme == "ssh":
        expect(
            host
            and parsed.username == "git"
            and parsed.password is None
            and (parsed.hostname or "").casefold() == host.casefold()
            and not parsed.query
            and not parsed.fragment
            and re.fullmatch(r"/[\w.-]+/[\w.-]+/?", parsed.path)
        )
        return url
    expect(
        parsed.scheme == "https"
        and parsed.hostname
        and not parsed.username
        and not parsed.password
        and not parsed.query
        and not parsed.fragment
        and re.fullmatch(r"/[\w.-]+/[\w.-]+/?", parsed.path)
    )
    expect("https://" + parsed.netloc == setting("PAPERHUB_GITHUB_ORIGIN", "github_origin").rstrip("/"))
    return url


def setting(variable, key):
    if variable in os.environ:
        return os.environ[variable]
    try:
        cfg_fd = _open_dir_nofollow(CONFIG, create=False)
        try:
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
            fd = os.open("config.toml", flags, dir_fd=cfg_fd)
        finally:
            os.close(cfg_fd)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            expect(stat.S_ISREG(info.st_mode) and info.st_size <= 65536)
            raw = stream.read(65537)
            expect(len(raw) <= 65536)
    except FileNotFoundError:
        return ""
    except OSError:
        raise Failure(
            3, "설정 파일 또는 상위 디렉터리를 안전하게 열 수 없습니다.", cli_code="unsafe_permissions"
        ) from None
    return tomllib.loads(raw.decode("utf-8")).get(key, "")


def project_url(project):
    expect(isinstance(project, str) and re.fullmatch("[a-fA-F0-9]{24}", project))
    # This setting belongs to the author, never to the fetched manifest.
    base = setting("PAPERHUB_OVERLEAF_BASE", "overleaf_base").rstrip("/")
    if Path(base).is_absolute():  # Local bare repositories for offline use.
        return str(Path(base, project).resolve(strict=True))
    parsed = urlsplit(base)
    expect(
        not re.search(r"[\s\\\x00-\x1f]", base)
        and parsed.scheme == "https"
        and parsed.username == "git"
        and parsed.hostname
        and parsed.password is None
        and not parsed.path
        and not parsed.query
        and not parsed.fragment
    )
    return base + "/" + project


def gitlink_ancestors(repo):
    raw = out(repo, "ls-files", "-z", "--stage", "--", "paper", "paper/overleaf", "overleaf", check=False)
    found = set()
    for rec in raw.split(b"\0"):
        if not rec:
            continue
        meta, sep, raw_path = rec.partition(b"\t")
        if sep and meta.startswith(b"160000 "):
            found.add(raw_path.decode("utf-8", errors="replace"))
    return found


NON_DIR_MANIFEST_ERR = "심볼릭 링크·서브모듈 또는 디렉터리가 아닌 항목이 포함된 manifest 경로는 사용할 수 없습니다."


def find_local_manifest(repo):
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    file_flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
    gitlinks = gitlink_ancestors(repo)
    root_fd = os.open(str(repo), os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        for candidate in MANIFEST_CANDIDATES:
            parts = candidate.split("/")
            cur_fd = os.dup(root_fd)
            prefix = ""
            try:
                missing = False
                for seg in parts[:-1]:
                    prefix = f"{prefix}/{seg}" if prefix else seg
                    if prefix in gitlinks:
                        raise Failure(3, NON_DIR_MANIFEST_ERR)
                    try:
                        next_fd = os.open(seg, dir_flags, dir_fd=cur_fd)
                    except OSError as e:
                        if e.errno in (errno.ELOOP, errno.ENOTDIR):
                            raise Failure(3, NON_DIR_MANIFEST_ERR) from None
                        if e.errno == errno.ENOENT:
                            missing = True
                            break
                        raise
                    try:
                        os.lstat(".git", dir_fd=next_fd)
                        has_nested_git = True
                    except FileNotFoundError:
                        has_nested_git = False
                    if has_nested_git:
                        os.close(next_fd)
                        raise Failure(3, NON_DIR_MANIFEST_ERR)
                    os.close(cur_fd)
                    cur_fd = next_fd
                if missing:
                    continue
                try:
                    file_fd = os.open(parts[-1], file_flags, dir_fd=cur_fd)
                except OSError as e:
                    if e.errno == errno.ELOOP:
                        raise Failure(3, "심볼릭 링크가 포함된 manifest 경로는 사용할 수 없습니다.") from None
                    if e.errno == errno.ENOENT:
                        continue
                    raise
                try:
                    expect(stat.S_ISREG(os.fstat(file_fd).st_mode))
                finally:
                    os.close(file_fd)
                return repo / candidate, candidate
            finally:
                os.close(cur_fd)
    finally:
        os.close(root_fd)
    return repo / ".paperhub.toml", ".paperhub.toml"


def _list_direct_tree(dest, tree_oid):
    entries = {}
    for row in git(dest, "ls-tree", "-z", "--end-of-options", tree_oid).stdout.split(b"\0"):
        if not row:
            continue
        metadata, name = row.split(b"\t", 1)
        mode, kind, oid = metadata.split()
        entries[name] = (mode, kind, oid.decode())
    return entries


def read_remote_manifest(dest):
    root_tree = out(dest, "rev-parse", "--verify", "--end-of-options", "FETCH_HEAD^{tree}").decode()
    for candidate in MANIFEST_CANDIDATES:
        parts = candidate.split("/")
        cur_tree = root_tree
        absent = False
        for seg in parts[:-1]:
            entry = _list_direct_tree(dest, cur_tree).get(seg.encode())
            if entry is None:
                absent = True
                break
            mode, kind, next_oid = entry
            if mode != b"040000" or kind != b"tree":
                raise Failure(3, "심볼릭 링크 또는 비디렉터리가 포함된 원격 manifest 경로는 사용할 수 없습니다.")
            cur_tree = next_oid
        if absent:
            continue
        leaf = _list_direct_tree(dest, cur_tree).get(parts[-1].encode())
        if leaf is None:
            continue
        mode, kind, blob_oid = leaf
        expect(kind == b"blob" and mode in (b"100644", b"100755"))
        raw = git(dest, "cat-file", "blob", "--end-of-options", blob_oid).stdout
        return candidate, raw
    raise Failure(
        3,
        "저장소에서 .paperhub.toml, paper/overleaf/.paperhub.toml 또는 overleaf/.paperhub.toml을 찾지 못했습니다.",
    )


def manifest(raw, default_path=None):
    expect(len(raw) <= 65536)
    doc = tomllib.loads(raw.decode())
    expect(doc.get("schema") == 1 and isinstance(doc.get("paper"), list))
    papers = {}
    for paper in doc["paper"]:
        slug = paper["slug"]
        expect(re.fullmatch(SLUG, slug) and slug not in papers)
        fallback = default_path if default_path is not None else ("paper/" + slug)
        path = paper.setdefault("path", fallback)
        expect(isinstance(path, str))
        if path != ".":
            expect(
                not re.search(r"[\\\x00-\x1f]|^[A-Za-z]:", path)
                and all(part not in ("", ".", "..") and part.casefold() != ".git" for part in path.split("/"))
                and path.split("/", 1)[0].casefold() not in (".github", ".paperhub.toml", ".gitignore")
            )
        papers[slug] = paper
    return papers


def source_approval(repo_url, slug):
    key = hashlib.sha256((repo_url + "\n" + slug).encode()).hexdigest()
    return CONFIG / ("source-" + key)


def approval_record(remote, paper):
    # What the user approved in setup: the Overleaf project, the mirror path and the target ref.
    return json.dumps({"overleaf": remote, "path": paper["path"], "ref": paper.get("ref")}, sort_keys=True).encode()


def check_approval(repo_url, paper):
    approved = source_approval(repo_url, paper["slug"])
    expected = approval_record(project_url(paper["sync"]["overleaf_project"]), paper)
    if not approved.exists() or private_read(approved) != expected:
        raise Failure(
            3,
            f"'{paper['slug']}'의 Overleaf 프로젝트, path 또는 ref가 setup에서 승인한 값과 다릅니다. "
            "아무것도 하지 않았습니다. 바뀐 manifest를 확인한 뒤 setup을 다시 실행해 승인하세요.",
        )


def add_sync_section(raw, slug, project):
    """Safely add `[paper.sync]` to an existing `[[paper]]` entry lacking `overleaf_project`."""
    text = raw.decode("utf-8")
    doc = tomllib.loads(text)
    wanted = copy.deepcopy(doc)
    matching = [p for p in wanted.get("paper", []) if isinstance(p, dict) and p.get("slug") == slug]
    expect(len(matching) == 1)
    sync_entry = matching[0].setdefault("sync", {})
    expect(isinstance(sync_entry, dict))
    had_sync_table = "sync" in next(p for p in doc["paper"] if isinstance(p, dict) and p.get("slug") == slug)
    sync_entry["overleaf_project"] = project
    if not had_sync_table:
        sync_entry.setdefault("exclude", list(EXCLUDES))
    if had_sync_table:
        # Insert `overleaf_project = "..."` right after the matching `[paper.sync]` header.
        sync_heads = re.compile(r"(?m)^\s*\[\s*paper\.sync\s*\][ \t]*(?:#[^\n]*)?$")
        for m in sync_heads.finditer(text):
            edited = text[: m.end()] + f'\noverleaf_project = "{project}"' + text[m.end() :]
            try:
                if tomllib.loads(edited) == wanted:
                    data = edited.encode("utf-8")
                    expect(len(data) <= 65536)
                    return data
            except ValueError:
                continue
    # Insert `[paper.sync]` at the end of the matching `[[paper]]` section (before the next `[[paper]]` or EOF).
    block = f'\n[paper.sync]\noverleaf_project = "{project}"\nexclude = {json.dumps(EXCLUDES)}\n'
    heads = list(re.finditer(r"(?m)^\s*\[\[\s*paper\s*\]\][ \t]*(?:#[^\n]*)?$", text))
    positions = [m.start() for m in heads[1:]] + [len(text)]
    for pos in positions:
        prefix = text[:pos].rstrip("\n")
        suffix = text[pos:]
        edited = prefix + "\n" + block + ("\n" + suffix if suffix else "")
        try:
            if tomllib.loads(edited) == wanted:
                data = edited.encode("utf-8")
                expect(len(data) <= 65536)
                return data
        except ValueError:
            continue
    raise Failure(3, "manifest의 [[paper]]와 [paper.sync] 구성을 확인하세요.")


def setup(repo, args):
    slug = args.slug
    project = args.overleaf.rstrip("/").rsplit("/", 1)[-1]
    url = project_url(project)
    repo_url = origin(repo)
    expect(args.overleaf in (project, url) and re.fullmatch(SLUG, slug))
    file, rel_manifest = find_local_manifest(repo)
    manifest_dir = overleaf_manifest_dir(rel_manifest)
    if manifest_dir is not None:
        default_path = manifest_dir
    elif args.overleaf_convention or slug == "overleaf":
        conv_dir = repo / OVERLEAF_CONVENTION_PATH
        fb_dir = repo / OVERLEAF_FALLBACK_PATH
        paper_parent = repo / "paper"
        gitlinks = gitlink_ancestors(repo)
        if (
            "paper" not in gitlinks
            and OVERLEAF_CONVENTION_PATH not in gitlinks
            and not paper_parent.is_symlink()
            and not (paper_parent / ".git").exists()
            and not conv_dir.is_symlink()
            and not (conv_dir / ".git").exists()
            and conv_dir.is_dir()
        ):
            default_path = OVERLEAF_CONVENTION_PATH
        elif (
            "paper" not in gitlinks
            and OVERLEAF_CONVENTION_PATH not in gitlinks
            and OVERLEAF_FALLBACK_PATH not in gitlinks
            and not paper_parent.is_symlink()
            and (not paper_parent.exists() or (paper_parent.is_dir() and not (paper_parent / ".git").exists()))
            and not conv_dir.is_symlink()
            and not conv_dir.exists()
            and not fb_dir.is_symlink()
            and not (fb_dir / ".git").exists()
            and fb_dir.is_dir()
        ):
            default_path = OVERLEAF_FALLBACK_PATH
        else:
            default_path = OVERLEAF_CONVENTION_PATH
    else:
        default_path = "paper/" + slug
    path = args.path or default_path
    expect(not file.is_symlink())
    raw = file.read_bytes() if file.exists() else b"schema = 1\n"
    existing = manifest(raw, manifest_dir).get(slug) if file.exists() else None
    expect(not existing or isinstance(existing.get("ref", ""), str))
    manifest_changed = False
    if existing:
        expect(not args.path or existing["path"] == path)
        sync = existing.setdefault("sync", {})
        expect(isinstance(sync, dict))
        if "overleaf_project" in sync:
            expect(sync["overleaf_project"] == project)
        else:
            raw = add_sync_section(raw, slug, project)
            manifest_changed = True
    else:
        raw += (
            f'\n[[paper]]\nslug = "{slug}"\npath = {json.dumps(path)}\nmain = "main.tex"\n'
            f'engine = "pdflatex"\n\n[paper.sync]\noverleaf_project = "{project}"\n'
            f"exclude = {json.dumps(EXCLUDES)}\n"
        ).encode()
        manifest_changed = True
    paper = manifest(raw, manifest_dir)[slug]
    expect(not out(repo, "ls-files", "--", ".env"))
    if git(repo, "check-ignore", "-q", "--", ".env", check=False).returncode:
        ignore = repo / ".gitignore"
        expect(not ignore.is_symlink())
        write_file(ignore, (ignore.read_bytes() if ignore.exists() else b"") + b"\n/.env\n")
    if manifest_changed:
        write_file(file, raw)
    CONFIG.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_file(source_approval(repo_url, slug), approval_record(url, paper))
    return {
        "configured": True,
        "slug": slug,
        "repo": str(repo),
        "manifest": rel_manifest,
        "path": paper["path"],
    }


@contextlib.contextmanager
def lock(path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.open("ab") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Failure(3, "다른 동기화가 진행 중입니다.") from None
        yield


def _raise_for_token_info(info):
    reason = info["reason"]
    src = info["source"] or "credentials.env"
    if reason == "bad_permissions":
        raise Failure(
            3,
            f"Overleaf 토큰 파일({src}) 권한이 0600이 아닙니다. `chmod 600`으로 잠그거나 "
            f"`! {get_base_prog()} sync token set`으로 다시 저장하세요 ({OVERLEAF_SETTINGS_URL}).",
            cli_code="unsafe_permissions",
            remediation=(("sync", "token", "set"), ("doctor", "--repo", ".", "--json")),
        )
    if reason == "not_gitignored":
        raise Failure(
            3,
            ".env 파일이 Git에서 무시되지 않거나 추적되고 있습니다. `.gitignore`에 `/.env`를 추가하고 "
            f"추적을 해제하거나 `! {get_base_prog()} sync token set`을 사용하세요 ({OVERLEAF_SETTINGS_URL}).",
            cli_code="unsafe_permissions",
            remediation=(("sync", "token", "set"), ("doctor", "--repo", ".", "--json")),
        )
    if reason == "symlink":
        raise Failure(
            3,
            f"Overleaf 토큰 파일({src})이 심볼릭 링크이거나 일반 파일이 아닙니다.",
            cli_code="unsafe_permissions",
            remediation=(("sync", "token", "set"), ("doctor", "--repo", ".", "--json")),
        )
    raise Failure(
        3,
        missing_overleaf_token_message(),
        cli_code="overleaf_token_missing",
        remediation=(("sync", "token", "set"), ("doctor", "--repo", ".", "--json")),
    )


def credential(repo):
    info = inspect_overleaf_token(repo)
    if not info["configured"]:
        _raise_for_token_info(info)
    path = (CONFIG / "credentials.env") if info["source"] == "credentials.env" else (Path(repo) / ".env")
    token = token_from(path)
    if info["age_warning"]:
        print("Overleaf token의 발급일이 335일 이상 지났습니다. 갱신하세요.", file=sys.stderr)
    return path, token


def askpass_env(script, path, kind, remote):
    return {
        "PAPERHUB_CREDENTIAL_HOST": urlsplit(remote).netloc.rsplit("@", 1)[-1],
        "GIT_ASKPASS": str(script),
        "PAPERHUB_CREDENTIAL_FILE": str(path),
        "PAPERHUB_CREDENTIAL_KIND": kind,
    }


def askpass(prompt):
    expect(stat.S_ISFIFO(os.fstat(sys.stdout.fileno()).st_mode))
    # Only git's askpass child of this helper holds a live ticket; a manual call has none or a used one.
    ticket = Path(os.environ["PAPERHUB_ASKPASS_TICKET"])
    expect(hashlib.sha256(private_read(ticket)).hexdigest() == os.environ["PAPERHUB_ASKPASS_TICKET_SHA256"])
    path = Path(os.environ["PAPERHUB_CREDENTIAL_FILE"])
    overleaf = os.environ["PAPERHUB_CREDENTIAL_KIND"] == "overleaf"
    address = re.fullmatch(r"(Username|Password) for '([^']+)': ?", prompt)
    expect(address)
    parsed = urlsplit(address[2])
    expect(parsed.scheme == "https" and parsed.netloc.rsplit("@", 1)[-1] == os.environ["PAPERHUB_CREDENTIAL_HOST"])
    if prompt.startswith("Username for "):
        value = b"git" if overleaf else b"x-access-token"
    else:
        expect(prompt.startswith("Password for "))
        ticket.unlink()  # consumed before the secret is written
        value = token_from(path) if overleaf else private_read(path).strip()
    sys.stdout.buffer.write(value + b"\n")


def initialize(repo):
    repo.mkdir(mode=0o700, exist_ok=True, parents=True)
    if not (repo / "HEAD").exists():
        out(repo, "init", "--bare", "--template=")


def tree(repo, commit):
    result = {}
    for row in git(repo, "ls-tree", "-rz", "--full-tree", commit).stdout.split(b"\0"):
        if row:
            metadata, name = row.split(b"\t", 1)
            mode, _, oid = metadata.split()
            result[name] = (mode, oid)
    return result


def belongs(name, path):
    if name in PROTECTED_OVERLEAF_MANIFESTS and path in (".", *OVERLEAF_CONVENTION_PATHS):
        return False
    if path == ".":
        return name.split(b"/", 1)[0] not in (b".paperhub.toml", b".gitignore", b".github")
    prefix = path.encode()
    return name == prefix or name.startswith(prefix + b"/")


def snapshot(cache, dest, head, paper, secrets):
    path = paper["path"]
    patterns = paper["sync"].get("exclude", EXCLUDES)
    expect(isinstance(patterns, list) and all(isinstance(p, str) for p in patterns))
    files = {}
    for name, (mode, oid) in tree(cache, head).items():
        if any(fnmatch.fnmatchcase(os.fsdecode(name), pat) for pat in patterns):
            continue
        if path == "." and not belongs(name, path):
            continue
        target = name if path == "." else path.encode() + b"/" + name
        if path in (".", *OVERLEAF_CONVENTION_PATHS) and target in PROTECTED_OVERLEAF_MANIFESTS:
            continue
        expect(mode in (b"100644", b"100755", b"120000"))
        data = git(cache, "cat-file", "blob", oid).stdout
        if leaks(data, secrets) or leaks(name, secrets):
            raise Failure(7, "secret 패턴이 있어 동기화를 중단했습니다.")
        files[target] = (mode, out(dest, "hash-object", "-w", "--stdin", data=data))
    return files


def last_sync(repo, parent, slug):
    fmt = "--format=%H%x00%(trailers:key=Paperhub-Sync,valueonly,separator=%x2c)%x00"
    for line in git(repo, "log", "--topo-order", fmt, parent).stdout.splitlines():
        fields = line.split(b"\0")
        if len(fields) == 3 and fields[1] == slug.encode():
            return fields[0]
    return None


def changed_tree(dest, files):
    entries = b"".join(mode + b" " + oid + b"\t" + name + b"\0" for name, (mode, oid) in files.items())
    out(dest, "read-tree", "--empty")
    out(dest, "update-index", "-z", "--index-info", data=entries)
    result = out(dest, "write-tree")
    expect(tree(dest, result) == files)
    return result


def status_of(repo, *paths):
    # status can otherwise invoke clean filters when checking a dirty index entry.
    settings = out(repo, "config", "--name-only", "--get-regexp", r"^filter\..*\.(clean|process)$", check=False)
    overrides = []
    for name in settings.decode().splitlines():
        overrides.extend(["-c", name + "="])
    return out(repo, *overrides, "status", "--porcelain", "--ignore-submodules=all", "--", *paths)


def report_heartbeat(slug, state):
    if not (isinstance(slug, str) and re.fullmatch(SLUG, slug) and state in HEARTBEAT_STATES):
        return
    if not TOKEN_FILE.is_file():
        print(HEARTBEAT_WARN, file=sys.stderr)
        return
    try:
        proc = subprocess.run(
            [
                sys.executable,
                "-I",
                str(SCRIPT.with_name("paperhub")),
                "--config-dir",
                str(CONFIG),
                "--token-file",
                str(TOKEN_FILE),
                "sync-heartbeat",
                slug,
                "--state",
                state,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=15,
        )
        if proc.returncode != 0:
            print(HEARTBEAT_WARN, file=sys.stderr)
    except (OSError, subprocess.SubprocessError):
        print(HEARTBEAT_WARN, file=sys.stderr)


def maybe_report_heartbeat(args, slug, state):
    if getattr(args, "dry_run", False):
        return
    target = getattr(args, "heartbeat_slug", None) or (slug if getattr(args, "report_heartbeat", False) else None)
    if target:
        report_heartbeat(target, state)


def sync_one(repo, dest, url, auth, auth_args, branch, paper, args, ask, path, secrets, *, json_mode=False):
    slug = paper["slug"]
    project = paper["sync"]["overleaf_project"]
    values = [slug, project, paper["path"], paper.get("ref", branch)]
    expect(all(isinstance(value, str) for value in values))
    if any(leaks(value.encode(), secrets) for value in values):
        raise Failure(7, "동기화 설정에서 secret 패턴을 발견했습니다.")
    remote = project_url(project)
    check_approval(url, paper)
    cache = CACHE / "overleaf" / (project + ".git")
    with lock(cache.with_suffix(".lock")):
        initialize(cache)
        until = cache / "retry-after"
        if until.exists() and int(until.read_text()) > time.time():
            print("Overleaf 요청 제한으로 다음 주기에 재시도합니다.", file=sys.stderr)
            return {"slug": slug, "status": "rate-limited", "changed_files": []}
        result = git(
            cache,
            "-c",
            "credential.helper=",
            # Work around Git 2.54–2.56 http.c underflow when 401 reauth is followed by 429 with
            # http.maxRetries=0 (`--rate_limit_retries` wraps 0 -> -1 and loops); 1 exits without
            # looping on affected Git and stays non-sleeping on patched Git.
            "-c",
            "http.maxRetries=1",
            "-c",
            "http.retryAfter=0",
            "-c",
            "http.maxRetryTime=0",
            "fetch",
            "--no-tags",
            "--no-recurse-submodules",
            remote,
            "HEAD",
            env=askpass_env(ask, path, "overleaf", remote) | {"HOME": str(dest.parent)},
            check=False,
        )
        if result.returncode:
            if re.search(
                rb"(?:(?:HTTP[^\n]{0,40}|error: )429\b|rate limited by\b|http\.maxRetryTime\b)", result.stderr, re.I
            ):
                until.write_text(str(int(time.time()) + 600))
                print("Overleaf 요청 제한으로 다음 주기에 재시도합니다.", file=sys.stderr)
                return {"slug": slug, "status": "rate-limited", "changed_files": []}
            auth_err = (
                rb"(?:(?:HTTP[^\n]{0,40}|error:\s*)(?:401|403)\b|authentication failed"
                rb"|could not read (?:username|password)|access denied"
                rb"|repository not found|remote: unauthorized)"
            )
            if re.search(auth_err, result.stderr, re.I):
                maybe_report_heartbeat(args, slug, "overleaf-auth")
            raise Failure(5, "Overleaf fetch 실패. token과 프로젝트 접근 권한을 확인하세요.")
        head = out(cache, "rev-parse", "FETCH_HEAD")
        mirrored = snapshot(cache, dest, head, paper, secrets)
    ref = paper.get("ref", branch)
    expect(isinstance(ref, str) and not ref.startswith("-"))
    full = "refs/heads/" + ref
    out(dest, "check-ref-format", full)
    if status_of(repo, paper["path"]):
        print(
            "Overleaf 사본 경로에 커밋하지 않은 변경이 있습니다. 다음 pull 전에 커밋하거나 되돌리세요.", file=sys.stderr
        )
    for attempt in range(2):
        out(dest, *auth_args, "fetch", "--no-tags", "--no-recurse-submodules", url, full, env=auth, org=True)
        parent = out(dest, "rev-parse", "FETCH_HEAD")
        base = tree(dest, parent)
        old = {k: v for k, v in base.items() if belongs(k, paper["path"])}
        last = last_sync(dest, parent, slug)
        previous = tree(dest, last) if last else {}
        prior = {k: v for k, v in previous.items() if belongs(k, paper["path"])}
        if old != prior and (last or old != mirrored):
            raise Failure(
                4,
                "원격 거울의 직접 수정을 overleaf-git으로 Overleaf에 먼저 반영하세요.",
                cli_code="direct_edit_conflict",
            )
        changed = sorted(k for k in old.keys() | mirrored.keys() if old.get(k) != mirrored.get(k))
        for name in changed:
            if leaks(name, secrets):
                raise Failure(7, "파일명에 secret 패턴이 있습니다.")
        decoded_changed = [os.fsdecode(name) for name in changed]
        if args.dry_run:
            if not json_mode:
                for decoded_name in decoded_changed:
                    print(json.dumps(decoded_name, ensure_ascii=True))
            return {"slug": slug, "status": "dry-run", "changed_files": decoded_changed}
        if not changed:
            if not json_mode:
                print("up-to-date")
            maybe_report_heartbeat(args, slug, "ok")
            return {"slug": slug, "status": "up-to-date", "changed_files": []}
        # An ancestor file outside the mirror may never be replaced by a directory.
        prefix = Path(paper["path"])
        expect(all(os.fsencode(p) not in base for p in prefix.parents if str(p) != "."))
        merged = {k: v for k, v in base.items() if k not in old} | mirrored
        new = changed_tree(dest, merged)
        message = (
            f"paper({slug}): sync Overleaf {head[:8].decode()}\n\n"
            f"Overleaf-Commit: {head.decode()}\nPaperhub-Sync: {slug}\n"
        )
        local = "refs/paperhub/sync/" + slug
        hint = "git push origin " + shlex.quote(local + ":" + full)
        if not args.push:
            pending = out(repo, "show", "-s", "--no-show-signature", "--format=%P%x00%T%x00%B", local, check=False)
            if pending == b"\0".join((parent, new, message.encode().rstrip())):
                if not json_mode:
                    print(hint)
                return {
                    "slug": slug,
                    "status": "staged",
                    "local_ref": local,
                    "target_ref": full,
                    "changed_files": [os.fsdecode(c) for c in changed],
                }
        commit = out(
            dest,
            "-c",
            "user.name=Paper Hub",
            "-c",
            "user.email=sync@invalid",
            "commit-tree",
            new,
            "-p",
            parent,
            data=message.encode(),
        ).decode()
        if not args.push:
            out(dest, "update-ref", local, commit)
            out(
                repo,
                "fetch",
                "--no-tags",
                "--no-write-fetch-head",
                "--no-recurse-submodules",
                str(dest),
                "+" + local + ":" + local,
            )
            if not json_mode:
                print(hint)
            return {
                "slug": slug,
                "status": "staged",
                "commit": commit,
                "local_ref": local,
                "target_ref": full,
                "changed_files": [os.fsdecode(c) for c in changed],
            }
        pushed = git(
            dest, *auth_args, "push", "--no-follow-tags", url, commit + ":" + full, env=auth, check=False, org=True
        )
        if pushed.returncode == 0:
            if not json_mode:
                print("동기화 완료")
            with contextlib.suppress(Failure, OSError, subprocess.SubprocessError):
                if out(repo, "symbolic-ref", "-q", "HEAD", check=False) == full.encode() and not status_of(repo):
                    local_head = out(repo, "rev-parse", "--verify", "HEAD", check=False)
                    if (
                        local_head
                        and git(dest, "merge-base", "--is-ancestor", local_head, parent, check=False).returncode == 0
                        and not json_mode
                    ):
                        print("로컬 branch는 git pull --ff-only로 갱신할 수 있습니다.")
                if TOKEN_FILE.is_file():
                    subprocess.run(
                        [
                            sys.executable,
                            "-I",
                            str(SCRIPT.with_name("paperhub")),
                            "--config-dir",
                            str(CONFIG),
                            "--token-file",
                            str(TOKEN_FILE),
                            "sync-hint",
                            slug,
                        ],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        check=False,
                    )
            maybe_report_heartbeat(args, slug, "ok")
            return {
                "slug": slug,
                "status": "pushed",
                "commit": commit,
                "target_ref": full,
                "changed_files": [os.fsdecode(c) for c in changed],
            }
        if attempt:
            maybe_report_heartbeat(args, slug, "push-failed")
            raise Failure(6, "push가 두 번 거부됐습니다. 원격 branch를 확인하세요.")
    return {"slug": slug, "status": "unknown", "changed_files": []}


def pull(repo, args, *, json_mode=False):
    url = origin(repo)
    path, token = credential(repo)
    expect(not leaks(url.encode(), (token,)))
    with tempfile.TemporaryDirectory() as tmp:
        dest = Path(tmp) / "snapshot.git"
        initialize(dest)
        ask = Path(tmp) / "askpass"
        ask.write_text("#!/bin/sh\nexec " + shlex.join([sys.executable, "-I", str(SCRIPT), "_askpass"]) + ' "$@"\n')
        ask.chmod(0o700)
        auth = {}
        auth_args = ()
        secrets = (token,)
        gh = CONFIG / "github-token"
        if gh.exists():
            value = private_read(gh).strip()
            expect(value)
            auth = askpass_env(ask, gh, "org", url)
            auth_args = ("-c", "credential.helper=")  # only this file, not the user's helper
            secrets += (value,)
        else:
            # Allow OS keychains by name. Never execute helper shell fragments from a repository.
            helper = setting("PAPERHUB_GIT_HELPER", "git_helper")
            if helper:
                expect(helper in ("osxkeychain", "libsecret", "manager", "manager-core", "cache"))
                out(dest, "config", "credential.helper", helper)
        expect(not leaks(url.encode(), secrets))
        # The organisation remote uses the user's normal git credentials (HOME, helper, SSH).
        info = out(dest, *auth_args, "ls-remote", "--symref", url, "HEAD", env=auth, org=True)
        match = re.search(rb"^ref: refs/heads/(.+)\tHEAD$", info, re.M)
        expect(match)
        expect(not leaks(match[1], secrets))
        branch = match[1].decode()
        fetch = ("fetch", "--no-tags", "--no-recurse-submodules", url, "refs/heads/" + branch)
        out(dest, *auth_args, *fetch, env=auth, org=True)
        rel_manifest, raw = read_remote_manifest(dest)
        default_path = overleaf_manifest_dir(rel_manifest)
        papers = manifest(raw, default_path)
        if args.slug:
            papers = {args.slug: papers[args.slug]}
        expect(args.all or len(papers) == 1)
        expect(not getattr(args, "heartbeat_slug", None) or len(papers) == 1)
        for paper in papers.values():  # Nothing happens unless every selected paper is approved.
            check_approval(url, paper)
        results = []
        for paper in papers.values():
            results.append(
                sync_one(repo, dest, url, auth, auth_args, branch, paper, args, ask, path, secrets, json_mode=json_mode)
            )
        return {"results": results}


class UsageExit(SystemExit):
    def __init__(self, message):
        super().__init__(2)
        self.usage_message = message


class CommandParser(argparse.ArgumentParser):
    def error(self, message):
        raise UsageExit("인자를 확인하세요. 명령 형식은 --help에서 볼 수 있습니다.")


def refuse_shell_tracing():
    if "BASH_XTRACEFD" in os.environ or "xtrace" in os.environ.get("SHELLOPTS", "").split(":"):
        raise Failure(3, "shell tracing을 끄세요.")


def warn_and_scrub_env(*, quiet=False):
    present = [name for name in IGNORED_VARIABLES if name in os.environ]
    if present:
        if not quiet:
            print(
                "경고: 환경 변수 " + ", ".join(present) + "는 무시합니다. shell 환경의 token은 코딩 에이전트를 포함한 "
                f"모든 자식 프로세스에 보입니다. 변수를 지우고 ! {get_base_prog()} sync token set 으로 저장하세요.",
                file=sys.stderr,
            )
        for name in present:
            del os.environ[name]


def _attach_sync_global_options(parser, *, is_root=False):
    default_bool = False if is_root else argparse.SUPPRESS
    default_opt = None if is_root else argparse.SUPPRESS
    parser.add_argument("--json", action="store_true", default=default_bool)
    parser.add_argument("--envelope", action="store_true", default=default_bool)
    parser.add_argument("--config-dir", dest="config_dir", default=default_opt)
    parser.add_argument("--token-file", dest="token_file", default=default_opt)
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for sub in action.choices.values():
                _attach_sync_global_options(sub, is_root=False)


def populate_sync_subparsers(sub):
    token = sub.add_parser("token")
    token.add_argument("action", choices=("set", "check"))
    token.add_argument("--repo", type=Path, default=None)
    for name in ("setup", "pull", "status", "timer"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--repo", type=Path, default=Path())
        if name == "setup":
            cmd.add_argument("--slug", required=True)
            cmd.add_argument("--overleaf", required=True)
            cmd.add_argument("--path")
            cmd.add_argument("--overleaf-convention", action="store_true")
        if name in ("pull", "timer"):
            cmd.add_argument("--push", action="store_true")
            cmd.add_argument("--report-heartbeat", action="store_true", dest="report_heartbeat")
            cmd.add_argument("--heartbeat-slug", dest="heartbeat_slug")
        if name == "pull":
            group = cmd.add_mutually_exclusive_group()
            group.add_argument("--slug")
            group.add_argument("--all", action="store_true")
            cmd.add_argument("--dry-run", action="store_true")
        if name == "timer":
            cmd.add_argument("action", choices=("install", "remove"))
            cmd.add_argument("--every", default="30m")


def build_sync_parser(prog=None):
    resolved_prog = prog
    if resolved_prog is None and os.environ.get("PAPERHUB_PROG"):
        resolved_prog = f"{get_base_prog()} sync"
    parser = CommandParser(prog=resolved_prog)
    sub = parser.add_subparsers(dest="sync_cmd", required=True)
    populate_sync_subparsers(sub)
    _attach_sync_global_options(parser, is_root=True)
    return parser


def resolve_git_repo(repo_arg):
    target = validate_no_secret_path(repo_arg or ".", "--repo").resolve()
    if not target.exists():
        raise Failure(
            4,
            "저장소 경로를 찾을 수 없습니다. 논문 Git 저장소 루트에서 실행하거나 --repo <경로>를 확인하세요.",
            cli_code="not_linked_repo",
        )
    res = git(target, "rev-parse", "--show-toplevel", check=False)
    if res.returncode != 0 or not res.stdout.strip():
        raise Failure(
            4,
            "Git 저장소가 아닙니다. 논문 Git 저장소 루트에서 실행하거나 --repo <경로>를 확인하세요.",
            cli_code="not_linked_repo",
        )
    return Path(os.fsdecode(res.stdout.strip()))


def sync_status_data(repo):
    file, rel_manifest = find_local_manifest(repo)
    if file.exists():
        default_path = overleaf_manifest_dir(rel_manifest)
        papers = manifest(file.read_bytes(), default_path)
        return [
            {
                "slug": p,
                "local_snapshot": bool(
                    out(repo, "rev-parse", "--verify", "-q", "refs/paperhub/sync/" + p, check=False)
                ),
            }
            for p in papers
        ]
    gitlinks = gitlink_ancestors(repo)
    for conv in OVERLEAF_CONVENTION_PATHS:
        conv_dir = repo / conv
        if (
            conv not in gitlinks
            and "paper" not in gitlinks
            and not conv_dir.is_symlink()
            and conv_dir.is_dir()
            and not (conv_dir / ".git").exists()
        ):
            return [{"slug": None, "path": conv, "local_snapshot": False}]
    raise Failure(
        4,
        "이 저장소에서 .paperhub.toml 또는 paper/overleaf 디렉터리를 찾지 못했습니다.",
        cli_code="not_linked_repo",
    )


def execute_sync(args, *, json_mode=False, envelope_mode=False):
    global CACHE, CONFIG, TOKEN_FILE
    refuse_shell_tracing()
    warn_and_scrub_env(quiet=(json_mode or envelope_mode))
    prev_config, prev_token, prev_cache = CONFIG, TOKEN_FILE, CACHE
    CONFIG = resolve_sync_config_dir(getattr(args, "config_dir", None))
    TOKEN_FILE = resolve_sync_token_file(CONFIG, getattr(args, "token_file", None))
    CACHE = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "paperhub"
    try:
        cmd_name = getattr(args, "sync_cmd", None) or getattr(args, "cmd", None)
        if getattr(args, "heartbeat_slug", None):
            expect(
                re.fullmatch(SLUG, args.heartbeat_slug),
                2,
                "유효한 slug 형식이 아닙니다.",
                cli_code="validation_error",
            )
        if cmd_name == "token":
            if args.action == "set":
                data = save_token(non_interactive=(json_mode or envelope_mode))
                return data, True
            repo_for_check = None
            raw_repo = getattr(args, "repo", None)
            target_dir = (
                validate_no_secret_path(raw_repo, "--repo").resolve() if raw_repo is not None else Path.cwd().resolve()
            )
            if target_dir.is_dir():
                res = git(target_dir, "rev-parse", "--show-toplevel", check=False)
                repo_for_check = Path(os.fsdecode(res.stdout.strip())) if res.returncode == 0 else None
            info = inspect_overleaf_token(repo_for_check)
            if not info["configured"]:
                _raise_for_token_info(info)
            data = {
                "configured": True,
                "source": info["source"],
                "mode_0600": info["mode_0600"],
                "gitignored": info["gitignored"],
                "age_warning": info["age_warning"],
                "settings_url": OVERLEAF_SETTINGS_URL,
            }
            if not (json_mode or envelope_mode):
                print(f"Overleaf Git token configured ({info['source']}, mode 0600).")
            return data, not (json_mode or envelope_mode)

        repo = resolve_git_repo(getattr(args, "repo", Path()))
        key = hashlib.sha256(out(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")).hexdigest()[:20]
        if cmd_name == "setup":
            with lock(CONFIG / ("manifest-" + hashlib.sha256(os.fsencode(repo)).hexdigest())):
                data = setup(repo, args)
            return data, not (json_mode or envelope_mode)
        if cmd_name == "pull":
            with lock(CACHE / "locks" / key):
                data = pull(repo, args, json_mode=(json_mode or envelope_mode))
            return data, not (json_mode or envelope_mode)
        if cmd_name == "timer":
            data = timer(repo, key, args)
            return data, not (json_mode or envelope_mode)
        data = sync_status_data(repo)
        if not (json_mode or envelope_mode):
            print(json.dumps(data, indent=2))
            return data, True
        return data, False
    finally:
        CONFIG = prev_config
        TOKEN_FILE = prev_token
        CACHE = prev_cache


def _peek_sync_cli_mode(argv):
    env_envelope = os.environ.get("PAPERHUB_JSON_ENVELOPE", "").strip().lower() in ("1", "true", "yes")
    envelope_mode = ("--envelope" in argv) or env_envelope
    json_mode = "--json" in argv
    cmd = ""
    for tok in argv:
        if tok in ("token", "setup", "pull", "status", "timer"):
            cmd = f"sync {tok}"
            break
    return cmd or "sync", json_mode, envelope_mode


def _emit_sync_failure(cmd_str, exit_code, cli_code, message, remediation_templates, *, json_mode, envelope_mode):
    raw_clean = re.sub(r"[\x00-\x09\x0b-\x1f\x7f-\x9f]", " ", str(message))
    raw_clean = CLAIM_TOKEN_RE.sub("[redacted-token]", raw_clean)
    clean_msg = TOKEN_SHAPE.sub(b"[redacted-token]", raw_clean.encode("utf-8", errors="replace")).decode(
        "utf-8", errors="replace"
    )
    if json_mode or envelope_mode:
        templates = remediation_templates or (("doctor", "--repo", ".", "--json"),)
        doc = {
            "ok": False,
            "api_version": API_VERSION,
            "command": cmd_str,
            "error": {
                "code": cli_code,
                "exit_code": exit_code,
                "message": clean_msg,
                "remediation": format_static_cmds(templates),
            },
        }
        sink = sys.stdout if envelope_mode else sys.stderr
        print(json.dumps(doc, ensure_ascii=False), file=sink)
    else:
        print(clean_msg, file=sys.stderr)


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "_askpass":
        refuse_shell_tracing()
        askpass(sys.argv[2])
        return
    parser = build_sync_parser()
    args = parser.parse_args()
    env_envelope = os.environ.get("PAPERHUB_JSON_ENVELOPE", "").strip().lower() in ("1", "true", "yes")
    envelope_mode = bool(getattr(args, "envelope", False) or env_envelope)
    json_mode = bool(getattr(args, "json", False))
    data, already_printed = execute_sync(args, json_mode=json_mode, envelope_mode=envelope_mode)
    if envelope_mode:
        doc = {
            "ok": True,
            "api_version": API_VERSION,
            "command": f"sync {args.sync_cmd}",
            "data": data,
            "next_actions": format_static_cmds((("sync", "status", "--repo", ".", "--json"), ("status", "--json"))),
        }
        print(json.dumps(doc, ensure_ascii=True))
    elif json_mode and not already_printed:
        print(json.dumps(data, ensure_ascii=True))


def timer(repo, key, args):
    match = re.fullmatch(r"([1-9]\d*)m", args.every)
    expect(match and 10 <= int(match[1]) <= 525600)
    minutes = int(match[1])
    install = args.action == "install"
    label = "paperhub-sync-" + key
    hb_record = CONFIG / ("timer-heartbeat-" + key)
    approved_hb = []
    if install and (args.report_heartbeat or args.heartbeat_slug):
        file, rel_manifest = find_local_manifest(repo)
        papers = manifest(file.read_bytes(), overleaf_manifest_dir(rel_manifest))
        expect(not args.heartbeat_slug or len(papers) == 1)
        approved_hb = [args.heartbeat_slug] if args.heartbeat_slug else sorted(papers)
        expect(all(isinstance(p, str) and re.fullmatch(SLUG, p) for p in approved_hb))
    default_cfg = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "paperhub"
    argv = [sys.executable, "-I", str(SCRIPT)]
    if default_cfg != CONFIG:
        argv.extend(["--config-dir", str(CONFIG)])
    if TOKEN_FILE != (CONFIG / "token"):
        argv.extend(["--token-file", str(TOKEN_FILE)])
    argv.extend(["pull", "--repo", str(repo), "--all"])
    if args.push:
        argv.append("--push")
    if args.report_heartbeat:
        argv.append("--report-heartbeat")
    if args.heartbeat_slug:
        argv.extend(["--heartbeat-slug", args.heartbeat_slug])

    def run(*command, data=None):
        if subprocess.run(command, input=data or b"", capture_output=True, timeout=30).returncode:
            raise Failure(3, "사용자 scheduler 설정을 확인하세요.")

    if sys.platform == "darwin":
        path = Path.home() / "Library" / "LaunchAgents" / (label + ".plist")
        domain = "gui/" + str(os.getuid())
        if path.exists():
            run("launchctl", "bootout", domain, str(path))
        if install:
            path.parent.mkdir(parents=True, exist_ok=True)
            write_file(path, plistlib.dumps({"Label": label, "ProgramArguments": argv, "StartInterval": minutes * 60}))
            run("launchctl", "bootstrap", domain, str(path))
        else:
            path.unlink(missing_ok=True)
    elif (
        shutil.which("systemctl")
        and subprocess.run(
            ["systemctl", "--user", "show-environment"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        ).returncode
        == 0
    ):
        folder = CONFIG.parent / "systemd" / "user"
        folder.mkdir(parents=True, exist_ok=True)
        service = folder / (label + ".service")
        unit = folder / (label + ".timer")
        if install:
            cmd = " ".join(json.dumps(a.replace("%", "%%").replace("$", "$$"), ensure_ascii=False) for a in argv)
            write_file(service, f"[Service]\nType=oneshot\nExecStart={cmd}\n".encode())
            write_file(
                unit,
                (
                    f"[Timer]\nOnActiveSec={minutes}min\nOnUnitInactiveSec={minutes}min\n"
                    "[Install]\nWantedBy=timers.target\n"
                ).encode(),
            )
            run("systemctl", "--user", "daemon-reload")
            run("systemctl", "--user", "enable", "--now", unit.name)
        else:
            run("systemctl", "--user", "disable", "--now", unit.name)
            service.unlink(missing_ok=True)
            unit.unlink(missing_ok=True)
            run("systemctl", "--user", "daemon-reload")
    else:
        current = subprocess.run(["crontab", "-l"], capture_output=True)
        expect(current.returncode == 0 or (current.returncode == 1 and b"no crontab" in current.stderr.lower()))
        lines = [s for s in current.stdout.decode().splitlines() if not s.endswith(" # " + label)]
        if install:
            expect(all("\n" not in s and "\r" not in s and "%" not in s for s in argv))
            lines.append(
                f"* * * * * test $(( $(date +\\%s) / 60 \\% {minutes} )) -eq 0 && " + shlex.join(argv) + " # " + label
            )
        run("crontab", "-", data=("\n".join(lines) + "\n").encode())
    if install:
        if approved_hb:
            CONFIG.mkdir(mode=0o700, parents=True, exist_ok=True)
            write_file(hb_record, json.dumps(approved_hb).encode())
        else:
            hb_record.unlink(missing_ok=True)
    else:
        recorded = []
        if hb_record.is_file():
            with contextlib.suppress(Failure, OSError, ValueError):
                parsed = json.loads(private_read(hb_record).decode())
                if isinstance(parsed, list):
                    recorded = [p for p in parsed if isinstance(p, str) and re.fullmatch(SLUG, p)]
            hb_record.unlink(missing_ok=True)
        if args.heartbeat_slug:
            expect(bool(re.fullmatch(SLUG, args.heartbeat_slug)))
            targets = [args.heartbeat_slug]
        else:
            targets = recorded
        for p in targets:
            report_heartbeat(p, "timer-paused")
    return {
        "action": args.action,
        "every": args.every,
        "push": bool(args.push),
        "repo": str(repo),
    }


if __name__ == "__main__":
    cmd_guess, json_guess, env_guess = _peek_sync_cli_mode(sys.argv[1:])
    try:
        main()
    except UsageExit as exc:
        _emit_sync_failure(
            cmd_guess,
            2,
            "usage_error",
            exc.usage_message,
            (("manifest", "--json"),),
            json_mode=json_guess,
            envelope_mode=env_guess,
        )
        sys.exit(2)
    except Failure as exc:
        _emit_sync_failure(
            cmd_guess,
            exc.code,
            exc.cli_code,
            exc.message,
            exc.remediation,
            json_mode=json_guess,
            envelope_mode=env_guess,
        )
        sys.exit(exc.code)
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError, EOFError, getpass.GetPassWarning):
        _emit_sync_failure(
            cmd_guess,
            3,
            "auth_required",
            "실패했습니다. 설정, 파일 권한과 저장소 연결을 확인하세요.",
            (("doctor", "--repo", ".", "--json"),),
            json_mode=json_guess,
            envelope_mode=env_guess,
        )
        sys.exit(3)
