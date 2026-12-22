"""hx.devin: Devin CLI (Cognition SWE-2.1) as a one-off local worker.

Facts measured on Devin CLI 3000.11.234 (2026-11-26, docs/audit/devin.md):

- Effort is part of the model id: ``swe-2-1-xhigh``, ``swe-2-1-max``
  (``devin models list --format json`` tags them ``cost_tier: Free``). The
  ``-lightning`` variants are billed ("High cost") and never allowed here.
- ``devin -p`` exits 0 even when a tool call was rejected: the run just stops.
  Results therefore come from the ``--export`` file (ATIF JSON), never from
  the exit code. Every agent step records ``model_name`` and
  ``extra.generation_model``, so the model that served each turn is verified.
- ``--config`` replaces the user config and Devin writes setup state back
  into it, so each run gets its own copy of ``team/devin-worker.config.json``.
- Print mode ignores the config's ``permission_mode``; it is passed as a flag.

The SWE-2.1 promotion (creator, 26 Nov 2026: free "for the next 2 weeks") is
a time-limited price, not a contract. Free routing stops at
``policy.devin.promo.ends_at`` (2026-12-10T10:00:00Z) and whenever the live
model list stops tagging the model Free. Either way the worker fails closed
and hx routes to the other pools.
"""

from __future__ import annotations

import argparse
import datetime
from decimal import Decimal
import errno
import fnmatch
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Any, BinaryIO

from hx import host, paths, spawn

PROVIDER = "devin"
CLOUD_ROUTE = "ocrun-devin-cloud"
FREE_TIER = "Free"
LOCAL_RAM_FLOOR_GIB = 1.2
LOCAL_RAM_FLOOR_BYTES = 1_288_490_189
GIB_BYTES = 1024 ** 3
DEFAULT_LOCAL_STAGE_PEAK_GIB = 0.5
DEFAULT_KINDS = ("routine", "investigate", "feature", "debug", "refactor", "test")
DEFAULT_MODELS = {"low": "swe-2-1-xhigh", "medium": "swe-2-1-xhigh", "high": "swe-2-1-xhigh", "max": "swe-2-1-max"}
KNOWN_TOOLS = ("webfetch", "websearch", "browser", "notebook", "ask_user", "upload_secrets")
CONFIG_FILE = "devin-config.json"
EXPORT_FILE = "export.json"
PID_FILE = "pid.txt"
SLOT_GRACE_S = 300
SLOT_LOCK_STALE_S = 30
SLOT_LOCK_WAIT_S = 10
LIVE_SESSIONS_FILE = "live-sessions.json"
LIVE_SESSIONS_TTL_S = 300
_AGENTS_UNSET = object()
ERROR_STATE_FILE = "devin-last-error.json"
QUOTA_ERROR_WINDOW_S = 30 * 60
# Devin's own rejection notices, matched at the start of an observation only:
REJECTION_PREFIXES = (
    "tool execution was rejected",
    "permission denied for this tool",
    "permission to run the command",
)
# Environment overrides that would change what a run uses; the flags win, but
SCRUBBED_ENV = ("DEVIN_MODEL", "DEVIN_PERMISSION_MODE", "DEVIN_SANDBOX", "DEVIN_VERBOSITY")
# Secrets in hx's environment would reach every shell command the worker runs.
SECRET_ENV_RE = re.compile(r"TOKEN|SECRET|PASSWORD|PASSWD|API_?KEY|CREDENTIAL|PRIVATE_KEY", re.IGNORECASE)
KEPT_SECRET_ENV = frozenset({"QUESTLOG_TOKEN_OPENCODE"})


class LocalMemoryRefusal(RuntimeError):
    """The machine has too little verified RAM for another local run."""


def _positive_finite_gib(value: object) -> bool:
    return (isinstance(value, (float, int)) and not isinstance(value, bool)
            and math.isfinite(value) and value > 0)


def local_stage_peak_gib(policy: dict[str, Any]) -> float:
    value = settings(policy).get("local_stage_peak_gb", DEFAULT_LOCAL_STAGE_PEAK_GIB)
    if not _positive_finite_gib(value):
        raise ValueError("policy.devin.local_stage_peak_gb must be a positive finite number")
    return float(value)


def _utcnow() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def settings(policy: dict[str, Any]) -> dict[str, Any]:
    return policy.get("devin") or {}


def cloud_settings(policy: dict[str, Any]) -> dict[str, Any]:
    cloud = settings(policy).get("cloud")
    return cloud if isinstance(cloud, dict) else {}


def state_dir() -> Path:
    env = os.environ.get("HX_STATE_DIR")
    return Path(env) if env else Path.home() / ".herdr-team" / "state"


def devin_bin(policy: dict[str, Any]) -> Path | None:
    raw = settings(policy).get("bin")
    if raw:
        path = Path(os.path.expandvars(os.path.expanduser(raw)))
        return path if path.exists() else None
    found = shutil.which("devin")
    return Path(found) if found else None


def worker_config_template(policy: dict[str, Any]) -> Path:
    raw = settings(policy).get("worker_config") or "team/devin-worker.config.json"
    path = Path(os.path.expanduser(raw))
    return path if path.is_absolute() else paths.package_root() / path


def allowed_models(policy: dict[str, Any]) -> list[str]:
    return list(settings(policy).get("allowed_models") or [])


def model_for_effort(effort: str | None, policy: dict[str, Any]) -> str:
    models = settings(policy).get("models") or DEFAULT_MODELS
    return models.get(effort or "medium") or models.get("medium") or DEFAULT_MODELS["medium"]


def model_id(label: Any) -> str | None:
    if not isinstance(label, str) or not label.strip():
        return None
    return re.sub(r"[^a-z0-9]+", "-", label.strip().lower()).strip("-") or None


def pane_model(name: str | None, reader=None) -> str | None:
    """The model a live Devin pane's footer reports, normalized to its policy id.

    Reuses the footer parser in ``hx.context``, the same source ``hx doctor``
    reads. A missing pane, an unreadable screen, a screen the host did not
    prove complete, or a missing or malformed footer is None: a caller must treat
    the model as unknown, never assume an allowed one.
    """
    if not name:
        return None
    try:
        from hx import context

        screen = (reader or context._herdr_read)(name, lines=8)
        if getattr(screen, "complete", None) is not True:
            return None
        return model_id(context._devin_footer_label(str(screen)))
    except Exception:
        return None


def _parse_ts(text: Any) -> datetime.datetime | None:
    if not isinstance(text, str) or not text:
        return None
    try:
        value = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if value.tzinfo is None:
        return None
    return value


def promo_status(policy: dict[str, Any], now: datetime.datetime | None = None) -> dict[str, Any]:
    """Whether free SWE-2.1 routing is allowed right now.

    A missing or unparseable end date counts as expired: renewed pricing
    verification and the user's approval are needed to set a new one.
    """
    now = now or _utcnow()
    promo = settings(policy).get("promo") or {}
    ends_at = _parse_ts(promo.get("ends_at"))
    if ends_at is None:
        return {"active": False, "ends_at": None, "reason": "no valid policy.devin.promo.ends_at"}
    if now >= ends_at:
        return {
            "active": False,
            "ends_at": ends_at.isoformat(),
            "reason": "SWE-2.1 promotion ended; re-verify pricing and get the user's approval before re-enabling",
        }
    return {
        "active": True,
        "ends_at": ends_at.isoformat(),
        "hours_left": round((ends_at - now).total_seconds() / 3600, 1),
        "reason": "promotion active",
    }


def devin_usable(policy: dict[str, Any], now: datetime.datetime | None = None) -> dict[str, Any]:
    promo = promo_status(policy, now)
    if not settings(policy).get("enabled"):
        return {"usable": False, "reason": "policy.devin.enabled is false", "promo": promo}
    if not promo["active"]:
        return {"usable": False, "reason": promo["reason"], "promo": promo}
    return {"usable": True, "reason": "promotion active", "promo": promo}


def list_models(bin_path: Path, timeout: float = 60.0) -> tuple[dict[str, Any] | None, str | None]:
    """``devin models list --format json`` as {model_uid: variant}.

    Refuse partial reads and malformed catalog structure. Untiered models
    (such as adaptive) are valid entries, but only an explicit Free tier
    passes preflight. A duplicate with any other tier, including no tier,
    takes precedence over a Free row for that model.
    """
    try:
        result = spawn.run(
            [str(bin_path), "models", "list", "--format", "json"],
            capture_output=True,
            timeout=timeout,
            encoding="utf-8",
            errors="replace",
        )
    except subprocess.TimeoutExpired:
        return None, f"devin models list timed out after {timeout:g}s"
    except Exception as exc:
        return None, f"devin models list failed: {exc}"
    if result.returncode != 0:
        return None, f"devin models list exited {result.returncode}: {(result.stderr or '')[:200]}"
    try:
        document = json.loads(result.stdout)
    except (json.JSONDecodeError, TypeError):
        return None, "devin models list returned no JSON (logged out?)"
    if not isinstance(document, dict) or not isinstance(document.get("families"), list):
        return None, "devin models list returned an incomplete catalog"
    variants: dict[str, Any] = {}
    for family in document["families"]:
        if not isinstance(family, dict) or not isinstance(family.get("variants"), list):
            return None, "devin models list returned an incomplete catalog"
        for variant in family["variants"]:
            uid = variant.get("model_uid") if isinstance(variant, dict) else None
            if not isinstance(uid, str) or not uid:
                return None, "devin models list returned an incomplete catalog"
            if uid not in variants or variants[uid].get("cost_tier") == FREE_TIER:
                variants[uid] = variant
    return variants, None


def preflight(
    policy: dict[str, Any],
    model: str,
    now: datetime.datetime | None = None,
    models_lister=list_models,
) -> dict[str, Any] | None:
    usable = devin_usable(policy, now)
    if not usable["usable"]:
        return {"kind": "policy", "reason": usable["reason"]}
    if model not in allowed_models(policy):
        return {"kind": "policy", "reason": f"model {model} is not in policy.devin.allowed_models"}
    bin_path = devin_bin(policy)
    if bin_path is None:
        return {"kind": "tool", "reason": "devin CLI not found (policy.devin.bin)"}
    if not worker_config_template(policy).exists():
        return {"kind": "tool", "reason": f"worker config missing: {worker_config_template(policy)}"}
    variants, error = models_lister(bin_path)
    if variants is None:
        return {"kind": "tool", "reason": error or "devin models list failed"}
    if not isinstance(variants, dict):
        return {"kind": "tool", "reason": "devin models list returned an incomplete catalog"}
    variant = variants.get(model)
    if not isinstance(variant, dict):
        return {"kind": "policy", "reason": f"{model} is not offered to this account"}
    tier = variant.get("cost_tier")
    if tier != FREE_TIER:
        return {"kind": "policy", "reason": f"{model} cost_tier is {tier!r}, not {FREE_TIER!r}; refusing a paid run"}
    return None


def build_command(
    bin_path: Path,
    model: str,
    prompt_path: Path,
    config_path: Path,
    export_path: Path,
    permission_mode: str,
) -> list[str]:
    # Trust is skipped because print mode cannot answer the trust prompt;
    return [
        str(bin_path),
        "-p",
        "--prompt-file",
        str(prompt_path),
        "--model",
        model,
        "--permission-mode",
        permission_mode,
        "--config",
        str(config_path),
        "--respect-workspace-trust",
        "false",
        "--export",
        str(export_path),
    ]


CLOUD_PROMPT_SUFFIX = """

Cloud execution instructions:
- Work in ~/repos/{repo} from origin/main.
- Create branch `{branch}` from origin/main (`git checkout -b {branch} origin/main`).
- Commit your changes and push the branch (`git push -u origin {branch}`).
- Never touch main; never open a PR.
- Finish by printing a final block formatted exactly like:
CLOUD-RESULT branch=<name> commit=<sha> acus=<number from devin_session_insights for this session or unknown> session=<session id or unknown>
followed by the test summary lines.
"""


def build_cloud_command(bin_path: Path, model: str, brief: str, repo: str, branch: str) -> list[str]:
    prompt = brief.rstrip() + CLOUD_PROMPT_SUFFIX.format(repo=repo, branch=branch)
    return [str(bin_path), "--cloud", "--model", model, "-p", prompt]


def record_cloud_quota(policy: dict[str, Any], reason: str, now: datetime.datetime) -> None:
    from hx import ledger

    hours = cloud_settings(policy).get("quota_stop_hours", 24)
    if type(hours) is not int or not 1 <= hours <= 8760:
        hours = 24
    until = now + datetime.timedelta(hours=hours)
    directory = cloud_slots_dir()
    with _slots_lock(directory):
        ledger._atomic_write_json(directory / "quota-stop.json", {
            "reason": reason, "until": until.isoformat(),
        })


def _cloud_quota_refusal(now: datetime.datetime) -> str | None:
    path = cloud_slots_dir() / "quota-stop.json"
    try:
        stop = json.loads(path.read_text(encoding="utf-8"))
        until = _parse_ts(stop.get("until")) if isinstance(stop, dict) else None
        if until is None or not stop.get("reason"):
            raise ValueError("invalid reason or expiry")
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        return f"Cannot verify Devin Cloud quota stop at {path}: {exc}"
    if now < until:
        return f"Devin Cloud stopped ({stop['reason']}) until {until.isoformat()}; move {path} to clear"
    return None


def cloud_refusal(policy: dict[str, Any], model: str, now: datetime.datetime) -> str | None:
    stop = _cloud_quota_refusal(now)
    if stop:
        return stop
    if not settings(policy).get("enabled"):
        return "policy.devin.enabled is false"
    cloud = cloud_settings(policy)
    if not cloud.get("enabled"):
        return "policy.devin.cloud.enabled is false"
    ends_at = _parse_ts(cloud.get("preview_ends_at"))
    if ends_at is None:
        return "no valid policy.devin.cloud.preview_ends_at"
    if now >= ends_at:
        return f"Devin Cloud SWE-2.1 preview ended at {ends_at.isoformat()}; refusing cloud run"
    if model not in allowed_models(policy):
        return f"model {model} is not in policy.devin.allowed_models"
    return None


class CloudMeteringBlocked(RuntimeError):
    pass


def _try_file_lock(handle: BinaryIO) -> bool:
    try:
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
            raise
        return False
    return True


def _write_cloud_metering(handle: BinaryIO, acus: float) -> None:
    handle.write(f"{acus}\n".encode("ascii"))
    handle.flush()
    os.fsync(handle.fileno())


CLOUD_METERING_REFUSAL = (
    "Devin Cloud metered usage or an unresolved metering receipt; "
    "refusing cloud run until policy.devin.cloud.allow_metered is true"
)


def _has_unlocked_metering_receipt(directory: Path) -> bool:
    for path in directory.iterdir():
        if not path.match("metering-*.json"):
            continue
        with path.open("r+b") as other:
            if _try_file_lock(other):
                return True
    return False


def cloud_metering_refusal(policy: dict[str, Any]) -> str | None:
    if cloud_settings(policy).get("allow_metered") is True:
        return None
    target = cloud_slots_dir()
    if not target.exists():
        return None
    with _slots_lock(target):
        if _has_unlocked_metering_receipt(target):
            return CLOUD_METERING_REFUSAL
    return None


@contextmanager
def cloud_metering(directory: Path, slot_id: str, allow_metered: bool):
    # A locked receipt is in flight. An unlocked receipt blocks even when its write failed.
    receipt = directory / f"metering-{slot_id}.json"
    with ExitStack() as stack:
        with _slots_lock(directory):
            if not allow_metered and _has_unlocked_metering_receipt(directory):
                raise CloudMeteringBlocked(CLOUD_METERING_REFUSAL)
            handle = stack.enter_context(receipt.open("x+b"))
            if not _try_file_lock(handle):
                raise OSError("could not lock new cloud metering receipt")
            os.fsync(handle.fileno())

        acus = None

        def record(value: float) -> None:
            nonlocal acus
            acus = value

        try:
            yield record
        finally:
            with _slots_lock(directory):
                try:
                    if acus is not None:
                        _write_cloud_metering(handle, acus)
                finally:
                    handle.close()
                if acus is None:
                    receipt.unlink()


def parse_cloud_result(text: str) -> dict[str, Any] | None:
    result = None
    highest_acus = None
    lines = text.splitlines()
    for index, line in enumerate(lines):
        parts = line.split()
        if not parts or parts[0] != "CLOUD-RESULT":
            continue
        fields = [part.partition("=") for part in parts[1:]]
        if any(not key or not sep or not value or value.startswith("<") for key, sep, value in fields):
            continue
        values = {key: value for key, _, value in fields}
        if not {"branch", "commit", "acus", "session"} <= values.keys():
            continue
        try:
            amounts = [
                float(value) for key, _, value in fields
                if key == "acus" and value.lower() != "unknown"
            ]
        except ValueError:
            continue
        if any(not math.isfinite(amount) or amount < 0 for amount in amounts):
            continue
        if amounts:
            highest_acus = max(max(amounts), highest_acus or 0.0)
        result = {
            "branch": values["branch"],
            "commit": values["commit"],
            "acus": highest_acus,
            "session_id": None if values["session"].lower() == "unknown" else values["session"],
            "test_summary": "\n".join(lines[index + 1:]).strip(),
        }
    return result


def _strip_json_comments(text: str) -> str:
    out: list[str] = []
    i = 0
    in_string = False
    while i < len(text):
        ch = text[i]
        if in_string:
            out.append(ch)
            if ch == "\\" and i + 1 < len(text):
                out.append(text[i + 1])
                i += 2
                continue
            if ch == '"':
                in_string = False
            i += 1
            continue
        if ch == '"':
            in_string = True
        elif ch == "/" and text[i : i + 2] == "//":
            i = text.find("\n", i)
            if i == -1:
                break
            continue
        elif ch == "/" and text[i : i + 2] == "/*":
            end = text.find("*/", i + 2)
            i = len(text) if end == -1 else end + 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _worker_config(policy: dict[str, Any]) -> dict[str, Any]:
    return json.loads(_strip_json_comments(worker_config_template(policy).read_text(encoding="utf-8")))


def one_off_config(policy: dict[str, Any], profile: str | None = None) -> dict[str, Any]:
    base = _worker_config(policy)
    if profile is None:
        return base
    from hx import profile as profile_mod

    named = profile_mod.get(profile, policy)
    if named is None:
        raise ValueError(f"unknown profile {profile}")
    return profile_mod.render_devin_config(named, base)


def denied_prefixes(config: dict[str, Any]) -> tuple[list[str], list[str]]:
    deny = (config.get("permissions") or {}).get("deny") or []
    commands: list[str] = []
    other: list[str] = []
    for rule in deny:
        if not isinstance(rule, str):
            continue
        match = re.fullmatch(r"Exec\((.*)\)", rule.strip())
        if match:
            commands.append(match.group(1))
        else:
            other.append(rule)
    return commands, other


def denied_tools(config: dict[str, Any]) -> list[str]:
    allow = ((config.get("permissions") or {}).get("allow") or [])
    return [
        tool for tool in KNOWN_TOOLS
        if not any(fnmatch.fnmatchcase(tool, pattern.lower()) for pattern in allow)
    ]


def _denied_lists(config: dict[str, Any]) -> tuple[str, str]:
    commands, other = denied_prefixes(config)
    return ", ".join(f"`{cmd}`" for cmd in commands), ", ".join(f"`{rule}`" for rule in other)


def denied_section(policy: dict[str, Any]) -> str:
    """The generated prompt header listing the worker config's denied rules.

    ``devin -p`` ends the whole run on the first denied tool call, so every
    worker prompt carries the deny list; it is read from the config each run,
    never copied by hand.
    """
    try:
        config = one_off_config(policy)
    except Exception:
        return ""
    return _denied_section_for_config(config)


def _denied_section_for_config(config: dict[str, Any]) -> str:
    commands, other = _denied_lists(config)
    tools = denied_tools(config)
    if not commands and not other and not tools:
        return ""
    denied = []
    if tools:
        denied.append("tools " + ", ".join(f"`{tool}`" for tool in tools))
    if commands:
        denied.append("command prefixes " + commands)
    lines = [
        "Denied for this one-off run: "
        + "; ".join(denied) + ". A denied call ends the run; fetch web pages with Python HTTP, not a tool."
    ] if denied else []
    if other:
        lines.append("Other denied rules: " + other + ".")
    return "\n".join(lines) + "\n\n"


def pane_config_template() -> Path:
    return paths.package_root() / "team" / "devin-pane.config.json"


def _pane_deny_line(commands: str, other: str) -> str:
    line = "Denied for you (a denied call cancels your turn): " + (commands or "no Exec prefixes")
    if other:
        line += ". Also denied: " + other
    return line + "."


PANE_RULES_FILE = "command-rules.md"
_PANE_RULES_SCHEMA = "hx-devin-command-rules-v1"
_PANE_NAME = re.compile(r"^[a-z0-9][a-z0-9-]*$")


class PaneRulesError(ValueError):
    """A local pane's enforcing config cannot produce a current rules file."""


class PaneRulesAuthorizationError(PaneRulesError):
    """The current seat may not manually write another pane's rules file."""


def _valid_pane_name(name: str) -> str:
    if not isinstance(name, str) or not _PANE_NAME.fullmatch(name):
        raise PaneRulesError("local Devin pane name is missing or unsafe")
    return name


def pane_rules_path(name: str) -> Path:
    return state_dir() / _valid_pane_name(name) / PANE_RULES_FILE


def _pane_config_path(name: str) -> Path:
    return state_dir() / _valid_pane_name(name) / "config.json"


def _parse_pane_config(raw: str, path: Path) -> dict[str, Any]:
    try:
        config = json.loads(_strip_json_comments(raw))
    except json.JSONDecodeError as exc:
        raise PaneRulesError(f"local Devin pane config is malformed: {path}") from exc
    if not isinstance(config, dict):
        raise PaneRulesError(f"local Devin pane config is malformed: {path}")
    return config


def _load_pane_config(name: str) -> dict[str, Any]:
    path = _pane_config_path(name)
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise PaneRulesError(f"local Devin pane config is missing or unreadable: {path}") from exc
    except UnicodeDecodeError as exc:
        raise PaneRulesError(f"local Devin pane config is malformed: {path}") from exc
    return _parse_pane_config(raw, path)


def _strict_permission_lists(config: dict[str, Any], name: str) -> tuple[list[str], list[str]]:
    permissions = config.get("permissions")
    if not isinstance(permissions, dict):
        raise PaneRulesError(f"local Devin pane config has no permissions object: {_pane_config_path(name)}")
    allow = permissions.get("allow")
    deny = permissions.get("deny")
    if (not isinstance(allow, list) or not isinstance(deny, list)
            or any(not isinstance(rule, str) or not rule.strip() for rule in allow + deny)):
        raise PaneRulesError(f"local Devin pane permissions are malformed: {_pane_config_path(name)}")
    return list(allow), list(deny)


def _permissions_digest(allow: list[str], deny: list[str]) -> str:
    canonical = json.dumps({"allow": allow, "deny": deny}, ensure_ascii=False,
                           sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _markdown_rules(rules: list[str]) -> list[str]:
    return [f"- `{rule}`" for rule in rules] or ["_None._"]


def render_pane_rules(name: str, config: dict[str, Any]) -> str:
    """Render only the safe permission subset of a pane's enforcing config."""
    _valid_pane_name(name)
    allow, deny = _strict_permission_lists(config, name)
    command_rules = [rule for rule in deny if re.fullmatch(r"Exec\(.*\)", rule.strip())]
    other_rules = [rule for rule in deny if rule not in command_rules]
    lines = [
        f"# Devin command rules for `{name}`",
        "",
        f"<!-- {_PANE_RULES_SCHEMA} permissions-sha256:{_permissions_digest(allow, deny)} -->",
        "",
        "Generated from `config.json` in this pane state directory. The config remains the enforcement",
        "boundary; this file copies only `permissions.allow` and `permissions.deny`, exactly and in order.",
        "Read it when the session starts and immediately after compaction. If it is missing, stale, or",
        "inconsistent, do not guess the rules: ask the lead to regenerate them with",
        f"`hx devin-rules write {name}`.",
        "",
        "## `permissions.allow` (exact, in order)",
        "",
        *_markdown_rules(allow),
        "",
        "## `permissions.deny` command rules (exact, in order)",
        "",
        "`Exec(...)` entries are denied command prefixes.",
        "",
        *_markdown_rules(command_rules),
        "",
        "## Other `permissions.deny` rules (exact, in order)",
        "",
        *_markdown_rules(other_rules),
        "",
    ]
    return "\n".join(lines)


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    try:
        with temp.open("xb") as handle:
            handle.write(data)
        os.replace(temp, path)
    finally:
        try:
            temp.unlink()
        except FileNotFoundError:
            pass


def _atomic_write_text(path: Path, text: str) -> None:
    _atomic_write_bytes(path, text.encode("utf-8"))


def write_pane_rules(name: str, *, dry_run: bool = False) -> dict[str, Any]:
    """Create or refresh one pane rules file from its current enforcing config."""
    path = pane_rules_path(name)
    expected = render_pane_rules(name, _load_pane_config(name))
    try:
        current = path.read_text(encoding="utf-8")
    except OSError:
        current = None
    changed = current != expected
    written = False
    if changed and not dry_run:
        try:
            _atomic_write_text(path, expected)
        except OSError as exc:
            raise PaneRulesError(f"local Devin command rules could not be written: {path}") from exc
        written = True
    return {
        "name": name,
        "path": str(path),
        "changed": changed,
        "written": written,
        "dry_run": dry_run,
    }


def configured_pane_names() -> list[str]:
    try:
        children = list(state_dir().iterdir())
    except OSError:
        return []
    return sorted(child.name for child in children
                  if child.is_dir() and _PANE_NAME.fullmatch(child.name)
                  and (child / "config.json").is_file())


def _manifest_denied_line() -> str:
    try:
        from hx import boundary

        commands, other = boundary.devin_deny_lists("pane")
    except Exception:
        return ""
    if not commands and not other:
        return ""
    return _pane_deny_line(
        ", ".join(f"`{cmd}`" for cmd in commands),
        ", ".join(f"`{rule}`" for rule in other),
    )


def pane_denied_line(name: str) -> str:
    """The short standing-rules pointer ``hx say`` appends for a local Devin pane.

    The file is regenerated atomically whenever the enforcing config's permission
    fields differ from it. A malformed config raises ``PaneRulesError``;
    callers must refuse the send rather than falling back to a copied deny list.
    """
    if not _pane_config_path(name).exists():
        # No enforcing config of its own (a cloud seat, or a pane from before the rules file):
        # the message carries the manifest list, because a send must not fail over a missing file.
        return _manifest_denied_line()
    result = write_pane_rules(name)
    return f"Your command rules: {result['path']}"


def _manual_rules_policy() -> dict[str, Any]:
    try:
        from hx import usage

        policy = usage.load_policy()
    except Exception as exc:
        raise PaneRulesAuthorizationError("pane rules authorization could not load the team policy") from exc
    if not isinstance(policy, dict):
        raise PaneRulesAuthorizationError("pane rules authorization found a malformed team policy")
    return policy


def _verified_rules_caller() -> tuple[host.Member, dict[str, host.Member], dict[str, Any]]:
    if os.environ.get("HX_OCRUN_SENDER"):
        raise PaneRulesAuthorizationError("one-off workers cannot manually regenerate pane rules")
    try:
        detected = host.detect()
        own = detected.own() if detected is not None else None
    except Exception as exc:
        raise PaneRulesAuthorizationError(f"pane rules authorization could not verify the caller: {exc}") from exc
    if not isinstance(own, dict):
        raise PaneRulesAuthorizationError("pane rules authorization requires a verified team terminal")
    team = str(own.get("team") or "")
    role = str(own.get("role") or "")
    name = str(own.get("name") or "")
    if (not host.HC_LABEL.fullmatch(team) or not host.HC_LABEL.fullmatch(role)
            or name != f"{team}-{role}" or own.get("kind") == "unknown"):
        raise PaneRulesAuthorizationError("pane rules authorization found an ambiguous caller identity")
    try:
        roster = detected.team(team + "-")
    except Exception as exc:
        raise PaneRulesAuthorizationError(f"pane rules authorization could not verify the live roster: {exc}") from exc
    if not isinstance(roster, dict):
        raise PaneRulesAuthorizationError("pane rules authorization found a malformed live roster")
    live_own = roster.get(name)
    if not isinstance(live_own, dict) or not host._same_bound_member(own, live_own):
        raise PaneRulesAuthorizationError("pane rules authorization could not match the caller in the live roster")
    for field in ("address", "session_id"):
        value = own.get(field)
        if not value:
            continue
        holders = [member_name for member_name, member in roster.items()
                   if isinstance(member, dict) and member.get(field) == value]
        if len(holders) != 1 or holders[0] != name:
            raise PaneRulesAuthorizationError(f"pane rules authorization found a non-unique caller {field}")
    return own, roster, _manual_rules_policy()


def _team_scoped_role(name: str, team: str) -> str:
    prefix = team + "-"
    if not name.startswith(prefix):
        raise PaneRulesAuthorizationError(f"pane {name} is outside the caller team {team}")
    role = name[len(prefix):]
    if not host.HC_LABEL.fullmatch(role):
        raise PaneRulesAuthorizationError(f"pane {name} has an ambiguous role")
    return role


def _local_builder_spec(policy: dict[str, Any], role: str) -> dict[str, Any]:
    seats = policy.get("team_v1") or {}
    spec = seats.get(role) if isinstance(seats, dict) else None
    if (isinstance(spec, dict) and spec.get("kind") == PROVIDER and spec.get("parent")
            and spec.get("pod") and not spec.get("slot")):
        return spec
    return {}


def _configured_local_rules_role(policy: dict[str, Any], role: str) -> bool:
    seats = policy.get("team_v1") or {}
    if isinstance(seats, dict) and role in seats:
        return bool(_local_builder_spec(policy, role))
    return role == "devin"


def _authorized_rules_seat(own: host.Member, role: str, policy: dict[str, Any], *,
                           target_exists: bool) -> bool:
    caller = str(own.get("role") or "")
    if caller == str(policy.get("lead_role") or "lead"):
        return True
    if target_exists:
        return False
    spec = _local_builder_spec(policy, role)
    return bool(spec and caller == str(spec.get("parent") or ""))


def _validated_live_rules_target(name: str, role: str, team: str, target: host.Member,
                                 policy: dict[str, Any]) -> None:
    seats = policy.get("team_v1") or {}
    spec = seats.get(role) if isinstance(seats, dict) else {}
    if isinstance(spec, dict) and spec.get("slot"):
        raise PaneRulesAuthorizationError(f"pane {name} is a cloud seat, not a local Devin pane")
    if (target.get("name") != name or target.get("team") != team or target.get("role") != role):
        raise PaneRulesAuthorizationError(f"live roster identity for {name} is ambiguous")
    if target.get("kind") != PROVIDER:
        raise PaneRulesAuthorizationError(f"live pane {name} is not a Devin pane")
    if "process_mode" in target and target.get("process_mode") != "local":
        raise PaneRulesAuthorizationError(f"live pane {name} is not a verified local Devin process")


def _authorize_manual_rules_write(name: str, own: host.Member, roster: dict[str, host.Member],
                                  policy: dict[str, Any]) -> None:
    team = str(own["team"])
    role = _team_scoped_role(name, team)
    target = roster.get(name)
    if not _authorized_rules_seat(own, role, policy, target_exists=target is not None):
        raise PaneRulesAuthorizationError(f"{own['name']} cannot manually regenerate rules for {name}")
    if target is not None:
        if not isinstance(target, dict):
            raise PaneRulesAuthorizationError(f"live roster identity for {name} is malformed")
        _validated_live_rules_target(name, role, team, target, policy)
        return
    if not _configured_local_rules_role(policy, role):
        raise PaneRulesAuthorizationError(
            f"pane {name} is not a configured local Devin builder seat; refusing launcher initialization")
    _strict_permission_lists(_load_pane_config(name), name)


def _policy_scoped_rules_identity(name: str, policy: dict[str, Any]) -> tuple[str, str]:
    team, role = host._split_name(name, policy=policy)
    if (not host.HC_LABEL.fullmatch(team) or not host.HC_LABEL.fullmatch(role)
            or name != f"{team}-{role}"):
        raise PaneRulesAuthorizationError(f"pane {name} has an ambiguous team or role")
    return team, role


def _roster_if_host_available(team: str) -> dict[str, host.Member] | None:
    try:
        detected = host.detect()
    except Exception as exc:
        raise PaneRulesAuthorizationError(
            f"cold pane initialization could not verify the live host: {exc}") from exc
    if detected is None:
        return None
    team_reader = getattr(detected, "team", None)
    if not callable(team_reader):
        raise PaneRulesAuthorizationError("cold pane initialization found a malformed live host")
    try:
        roster = team_reader(team + "-")
    except Exception as exc:
        raise PaneRulesAuthorizationError(
            f"cold pane initialization could not verify the live roster: {exc}") from exc
    if not isinstance(roster, dict):
        raise PaneRulesAuthorizationError("cold pane initialization found a malformed live roster")
    return roster


def _authorize_cold_rules_init(name: str, policy: dict[str, Any]) -> None:
    if os.environ.get("HX_OCRUN_SENDER"):
        raise PaneRulesAuthorizationError("one-off workers cannot initialize pane rules")
    _valid_pane_name(name)
    team, role = _policy_scoped_rules_identity(name, policy)
    if not _configured_local_rules_role(policy, role):
        raise PaneRulesAuthorizationError(
            f"pane {name} is not a configured local Devin builder seat; refusing cold initialization")
    roster = _roster_if_host_available(team)
    if roster is not None and name in roster:
        raise PaneRulesAuthorizationError(f"pane {name} is already live; refusing cold initialization")


def initialize_pane_rules(name: str, *, dry_run: bool = False) -> dict[str, Any]:
    """Initialize a cold pane's exact enforcing config and its generated rules file."""
    _authorize_cold_rules_init(name, _manual_rules_policy())
    template = pane_config_template()
    try:
        template_bytes = template.read_bytes()
    except OSError as exc:
        raise PaneRulesError(f"local Devin pane config template is missing or unreadable: {template}") from exc
    try:
        template_text = template_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise PaneRulesError(f"local Devin pane config template is malformed: {template}") from exc
    template_config = _parse_pane_config(template_text, template)
    expected_rules = render_pane_rules(name, template_config)
    config_path = _pane_config_path(name)
    rules_path = pane_rules_path(name)
    try:
        current_config = config_path.read_bytes()
    except OSError:
        current_config = None
    try:
        current_rules = rules_path.read_text(encoding="utf-8")
    except OSError:
        current_rules = None
    config_changed = current_config != template_bytes
    rules_changed = current_rules != expected_rules
    config_written = False
    rules_written = False
    if not dry_run:
        # The seat may have started while the template was read.
        _authorize_cold_rules_init(name, _manual_rules_policy())
        if config_changed:
            try:
                _atomic_write_bytes(config_path, template_bytes)
            except OSError as exc:
                raise PaneRulesError(f"local Devin pane config could not be initialized: {config_path}") from exc
            config_written = True
        try:
            enforcing_bytes = config_path.read_bytes()
        except OSError as exc:
            raise PaneRulesError(f"local Devin pane config could not be verified: {config_path}") from exc
        if enforcing_bytes != template_bytes:
            raise PaneRulesError(f"local Devin pane config changed during cold initialization: {config_path}")
        if rules_changed:
            try:
                _atomic_write_text(rules_path, expected_rules)
            except OSError as exc:
                raise PaneRulesError(f"local Devin command rules could not be written: {rules_path}") from exc
            rules_written = True
    return {
        "name": name,
        "path": str(rules_path),
        "config_path": str(config_path),
        "changed": config_changed or rules_changed,
        "written": config_written or rules_written,
        "dry_run": dry_run,
        "config_changed": config_changed,
        "config_written": config_written,
        "rules_changed": rules_changed,
        "rules_written": rules_written,
    }


def _authorize_manual_rules_writes(names: list[str]) -> tuple[host.Member, dict[str, host.Member], dict[str, Any]]:
    own, roster, policy = _verified_rules_caller()
    for name in names:
        _valid_pane_name(name)
        _authorize_manual_rules_write(name, own, roster, policy)
    return own, roster, policy


def devin_rules_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="hx devin-rules")
    parser.add_argument("action", choices=["write", "init"])
    parser.add_argument("names", nargs="*")
    parser.add_argument("--all", action="store_true", help="write rules for every configured pane state on your team")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)
    if args.all and args.names:
        parser.error("--all cannot be combined with pane names")
    if args.action == "init":
        if args.all or len(args.names) != 1:
            parser.error("init names exactly one cold local Devin pane")
    elif not args.all and not args.names:
        parser.error("name at least one configured local Devin pane or use --all")
    try:
        if args.action == "init":
            rows = [initialize_pane_rules(args.names[0], dry_run=args.dry_run)]
        else:
            if args.all:
                own, roster, policy = _verified_rules_caller()
                prefix = str(own["team"]) + "-"
                names = [name for name in configured_pane_names()
                         if name.startswith(prefix) and host.HC_LABEL.fullmatch(name[len(prefix):])]
                if not names:
                    raise PaneRulesAuthorizationError("no configured local Devin pane states belong to the caller team")
                for name in names:
                    _authorize_manual_rules_write(name, own, roster, policy)
            else:
                names = list(args.names)
                _authorize_manual_rules_writes(names)
            rows = [write_pane_rules(name, dry_run=args.dry_run) for name in names]
    except PaneRulesError as exc:
        print(f"hx devin-rules: {exc}", file=sys.stderr)
        return 1
    if args.as_json:
        print(json.dumps(rows, indent=2))
    else:
        for row in rows:
            action = "would write" if args.dry_run and row["changed"] else (
                "written" if row["written"] else "unchanged")
            print(f"{row['name']}: {action} {row['path']}")
    return 0


def cloud_pane_denied_line() -> str:
    """The prompt policy line for a verified attached Free cloud pane.

    It comes only from the manifest's cloud-only section, never from the local
    pane config. ``""`` leaves the message unchanged when the manifest cannot
    be read, so a message never fails because the policy line was unavailable.
    """
    try:
        from hx import boundary

        summary = boundary.cloud_summary()
        allow = boundary.cloud_allow_exec()
        commands, other = boundary.cloud_deny_lists()
    except Exception:
        return ""
    parts: list[str] = []
    if summary:
        parts.append(summary.rstrip(".") + ".")
    if allow:
        parts.append("Allowed: " + ", ".join(f"`{cmd}`" for cmd in allow) + ".")
    deny = "Denied for you (a denied call cancels your turn): " + (
        ", ".join(f"`{cmd}`" for cmd in commands) or "no Exec prefixes")
    if other:
        deny += ". Also denied: " + ", ".join(f"`{rule}`" for rule in other)
    parts.append(deny + ".")
    return " ".join(parts)


def prepare_run(
    run_dir: Path,
    prompt: str,
    policy: dict[str, Any],
    profile: str | None = None,
) -> dict[str, Path]:
    run_dir.mkdir(parents=True, exist_ok=True)
    prompt_path = run_dir / "prompt.md"
    config_path = run_dir / CONFIG_FILE
    rendered = one_off_config(policy, profile)
    prompt_path.write_text(_denied_section_for_config(rendered) + prompt, encoding="utf-8")
    if profile is None:
        shutil.copyfile(worker_config_template(policy), config_path)
    else:
        config_path.write_text(json.dumps(rendered, indent=2) + "\n", encoding="utf-8")
    return {
        "prompt": prompt_path,
        "config": config_path,
        "export": run_dir / EXPORT_FILE,
        "pid": run_dir / PID_FILE,
    }


def scrubbed_env_names(environ: dict[str, str] | None = None) -> list[str]:
    environ = os.environ if environ is None else environ
    names = [k for k in environ if k.upper() in SCRUBBED_ENV]
    names += [k for k in environ if SECRET_ENV_RE.search(k) and k.upper() not in KEPT_SECRET_ENV]
    return sorted(set(names))


def run_env() -> dict[str, str]:
    env = dict(os.environ)
    for key in scrubbed_env_names(env):
        env.pop(key, None)
    return env


def slots_dir() -> Path:
    return state_dir() / "devin-slots"


def cloud_slots_dir() -> Path:
    return state_dir() / "devin-cloud-slots"


def _attached_free_cloud_holders() -> dict[str, tuple[str, str]]:
    """Map holder terminals to the name and resume fingerprint of a Free slot."""
    from hx import cloud_worker

    try:
        registry = cloud_worker.load_registry()
    except (OSError, ValueError):
        return {}
    holders: dict[str, tuple[str, str]] = {}
    conflicts: set[str] = set()
    for entry in registry["slots"]:
        if entry.get("status") != "attached":
            continue
        if not cloud_worker._is_free(entry):
            continue
        terminal = entry.get("holder_terminal")
        holder = entry.get("holder_name")
        if not cloud_worker._valid_terminal(terminal) or not cloud_worker._valid_holder_name(holder):
            continue
        if terminal in holders:
            conflicts.add(terminal)
        fingerprint = hashlib.sha256(entry["session_id"].encode("utf-8")).hexdigest()
        holders[terminal] = (holder, fingerprint)
    for terminal in conflicts:
        holders.pop(terminal, None)
    return holders


def _is_verified_attached_free_cloud_pane(
    member: host.Member, holders: dict[str, tuple[str, str]]
) -> bool:
    if member.get("kind") != PROVIDER or member.get("process_mode") != "cloud":
        return False
    address = member.get("address")
    name = member.get("name")
    if not isinstance(address, str) or not address or not isinstance(name, str) or not name:
        return False
    return holders.get(address) == (name, member.get("devin_resume_fingerprint"))


def verified_attached_free_cloud_pane(member: host.Member) -> bool:
    try:
        holders = _attached_free_cloud_holders()
    except Exception:
        return False
    return _is_verified_attached_free_cloud_pane(member, holders)


def live_sessions(agents: list[host.Member] | None) -> list[dict[str, Any]] | None:
    """Devin-kind host panes that count against the local concurrency pool.

    Any name counts: a Devin pane outside the team prefix still shares the
    account's concurrency. An unknown roster, or any entry whose provider kind
    is unresolved, makes the account-wide Devin count unknown: return ``None``
    so admission refuses until the entry resolves. A name never decides a kind.

    Only a pane positively verified as an attached Free cloud holder is
    excluded: its live foreground process is a Devin cloud resume and the
    cloud registry matches its terminal, name, and resumed session.
    Every other Devin pane, including unverified cloud modes, stays counted.
    """
    if agents is None:
        return None
    if any(a.get("kind") == "unknown" for a in agents):
        return None
    holders: dict[str, tuple[str, str]] | None = None
    sessions: list[dict[str, Any]] = []
    for member in agents:
        if member.get("kind") != PROVIDER:
            continue
        if member.get("process_mode") == "cloud":
            if holders is None:
                holders = _attached_free_cloud_holders()
            if _is_verified_attached_free_cloud_pane(member, holders):
                continue
        sessions.append({
            "name": member["name"] or None,
            "status": member["status"],
            "cwd": member["cwd"],
        })
    return sessions


def _live_sessions_path() -> Path:
    return slots_dir() / LIVE_SESSIONS_FILE


def _read_live_sessions() -> list[dict[str, Any]] | None:
    from hx.usage import live_members

    try:
        return live_sessions(live_members())
    except Exception:
        return None


def mark_live_sessions(sessions: list[dict[str, Any]], now: datetime.datetime | None = None) -> None:
    """Record the latest live Devin pane snapshot for diagnostics.

    Written by ``hx usage``/``hx route`` snapshots for diagnostics. Admission
    always refreshes the live pane list rather than trusting this cache.
    """
    now = now or _utcnow()
    expires = now + datetime.timedelta(seconds=LIVE_SESSIONS_TTL_S)
    payload = json.dumps(
        {"taken_at": now.isoformat(), "expires_at": expires.isoformat(), "sessions": sessions}
    )
    try:
        slots_dir().mkdir(parents=True, exist_ok=True)
        with _slots_lock():
            _live_sessions_path().write_text(payload, encoding="utf-8")
    except (TimeoutError, OSError):
        pass


@contextmanager
def _slots_lock(directory: Path | None = None):
    lock = (directory or slots_dir()) / ".lock"
    deadline = time.monotonic() + SLOT_LOCK_WAIT_S
    while True:
        try:
            os.close(os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            break
        except FileExistsError:
            try:
                if time.time() - lock.stat().st_mtime > SLOT_LOCK_STALE_S:
                    lock.unlink()
                    continue
            except OSError:
                pass
            if time.monotonic() >= deadline:
                raise TimeoutError("devin slot lock busy")
            time.sleep(0.05)
    try:
        yield
    finally:
        try:
            lock.unlink()
        except OSError:
            pass


@contextmanager
def local_admission_lock():
    """Serialize local RAM checks and publication, never the worker lifetime.

    The stable OS lock cannot age out during a slow reading. Also take the
    existing slot marker to coordinate with Devin slot updates and releases.
    """
    directory = slots_dir()
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / ".ram.guard").open("a+b") as guard:
        guard.seek(0)
        deadline = time.monotonic() + SLOT_LOCK_WAIT_S
        while not _try_file_lock(guard):
            if time.monotonic() >= deadline:
                raise TimeoutError("local RAM admission busy")
            time.sleep(0.05)
        with _slots_lock(directory):
            yield


def reserved_local_gib(*, prune: bool = False, now: datetime.datetime | None = None) -> Decimal:
    """Count each live budget once. Only callers holding local_admission_lock may prune."""
    now = now or _utcnow()
    reserved = Decimal(0)
    for data in active_slots(now=now, strict=True):
        if _slot_owner_exited(data):
            continue
        peak = data.get("stage_peak_gb")
        # Older Devin slots predate explicit stage budgets.
        reserved += Decimal(str(peak if _positive_finite_gib(peak) else DEFAULT_LOCAL_STAGE_PEAK_GIB))
    try:
        claims = [path for path in slots_dir().iterdir() if path.match("ram-*.json")]
    except FileNotFoundError:
        return reserved
    for path in claims:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            continue
        owner = data.get("id") if isinstance(data, dict) else None
        if not isinstance(owner, str) or not owner or path.name != f"ram-{owner}.json":
            raise ValueError("invalid RAM reservation owner")
        expires = _parse_ts(data.get("expires_at"))
        peak = data.get("stage_peak_gb")
        if expires is None or not _positive_finite_gib(peak):
            raise ValueError("invalid RAM reservation")
        if now < expires:
            reserved += Decimal(str(peak))
        elif prune:
            path.unlink(missing_ok=True)
    return reserved


def publish_ocrun_ram(stage_peak_gib: float, timeout: float) -> tuple[Path, str]:
    """Publish under local_admission_lock without consuming a Devin seat."""
    owner = uuid.uuid4().hex
    path = slots_dir() / f"ram-{owner}.json"
    expires = _utcnow() + datetime.timedelta(seconds=timeout + SLOT_GRACE_S)
    payload = {"id": owner, "stage_peak_gb": stage_peak_gib, "expires_at": expires.isoformat()}
    tmp = path.with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return path, owner


def _require_local_ram(stage_peak_gib: float, now: datetime.datetime) -> None:
    from hx.usage import free_memory_gb

    try:
        free = free_memory_gb()
    except Exception:
        free = None
    if not _positive_finite_gib(free):
        raise LocalMemoryRefusal("free RAM is unavailable; local Devin admission requires a measurement")
    try:
        reserved = reserved_local_gib(prune=True, now=now)
    except Exception:
        raise LocalMemoryRefusal("heavy-seat RAM reservations are unreadable") from None
    free_bytes = Decimal(str(float(free) * GIB_BYTES))
    required_bytes = (Decimal(LOCAL_RAM_FLOOR_BYTES)
                      + reserved * GIB_BYTES
                      + Decimal(str(stage_peak_gib)) * GIB_BYTES)
    if free_bytes < required_bytes:
        raise LocalMemoryRefusal(
            f"{free:.2f} GiB free cannot leave {LOCAL_RAM_FLOOR_GIB:.2f} GiB after "
            f"{stage_peak_gib:.2f} GiB for this stage and {reserved:.2f} GiB reserved by local runs"
        )


def _acquire_slot_in(
    directory: Path,
    max_concurrent: int,
    timeout: float,
    info: dict[str, Any],
    base_held: int,
    now: datetime.datetime,
) -> Path | None:
    if max_concurrent < 1:
        return None
    directory.mkdir(parents=True, exist_ok=True)
    expires = now + datetime.timedelta(seconds=timeout + SLOT_GRACE_S)
    payload = json.dumps({**info, "taken_at": now.isoformat(), "expires_at": expires.isoformat()})
    try:
        with local_admission_lock():
            active: list[Path] = []
            free: Path | None = None
            for index in range(int(max_concurrent)):
                slot = directory / f"slot-{index}.json"
                if slot.exists() and not _slot_reclaimable(slot, now):
                    active.append(slot)
                elif free is None:
                    free = slot
            if free is not None and base_held + len(active) < int(max_concurrent):
                peak = info.get("stage_peak_gb")
                if peak is not None:
                    _require_local_ram(float(peak), now)
                free.write_text(payload, encoding="utf-8")
                return free
    except (TimeoutError, OSError):
        return None
    return None


def acquire_slot(
    max_concurrent: int,
    timeout: float,
    info: dict[str, Any],
    now: datetime.datetime | None = None,
) -> Path | None:
    now = now or _utcnow()
    if max_concurrent < 1:
        return None
    live = _read_live_sessions()
    if live is None:
        return None
    return _acquire_slot_in(slots_dir(), max_concurrent, timeout, info, len(live), now)


def acquire_cloud_slot(
    max_concurrent: int,
    timeout: float,
    info: dict[str, Any],
    now: datetime.datetime | None = None,
    *,
    reservation: str | None = None,
) -> Path | None:
    directory = cloud_slots_dir()
    directory.mkdir(parents=True, exist_ok=True)
    with _slots_lock(directory):
        now = now or _utcnow()
        active = _active_slots_in(directory, now)
        queued = info.get("queued")
        owner = None
        if queued:
            path = Path(queued)
            if not path.is_file():
                return None
            owner = next((p for p, data in active.items()
                          if data.get("queued") and Path(data["queued"]) == path), None)
        if reservation is not None:
            if owner is None or active[owner].get("id") != reservation:
                return None
            del active[owner]
        elif owner is not None:
            return None
        if len(active) >= max_concurrent:
            return None
        slots = (directory / f"slot-{i}.json" for i in range(max_concurrent))
        slot = owner or next(p for p in slots if p not in active)
        expires = now + datetime.timedelta(seconds=timeout + SLOT_GRACE_S)
        payload = {**info, "taken_at": now.isoformat(), "expires_at": expires.isoformat()}
        tmp = slot.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        os.replace(tmp, slot)
        return slot


def _slot_reclaimable(slot: Path, now: datetime.datetime) -> bool:
    if _slot_expired(slot, now):
        return True
    try:
        data = json.loads(slot.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return True
    if not isinstance(data, dict):
        return True
    return _slot_owner_exited(data)


def _slot_owner_exited(data: dict[str, Any]) -> bool:
    hx_pid = data.get("hx_pid")
    return (
        isinstance(hx_pid, int)
        and not isinstance(hx_pid, bool)
        and hx_pid > 0
        and not pid_alive(hx_pid)
    )


def _slot_expired(slot: Path, now: datetime.datetime) -> bool:
    try:
        data = json.loads(slot.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return True
    expires = _parse_ts(data.get("expires_at")) if isinstance(data, dict) else None
    return expires is None or now >= expires


def renew_slot(
    slot: Path | None,
    slot_id: str | None,
    lease_seconds: float,
    now: datetime.datetime | None = None,
) -> bool:
    if slot is None:
        return False
    if isinstance(lease_seconds, bool) or not isinstance(lease_seconds, (int, float)) or lease_seconds < 0:
        return False
    now = now or _utcnow()
    expires = now + datetime.timedelta(seconds=float(lease_seconds) + SLOT_GRACE_S)
    try:
        with _slots_lock():
            try:
                data = json.loads(slot.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return False
            if not isinstance(data, dict):
                return False
            if slot_id is not None and data.get("id") != slot_id:
                return False
            data["expires_at"] = expires.isoformat()
            tmp = slot.with_name(slot.name + f".{os.getpid()}.tmp")
            tmp.write_text(json.dumps(data), encoding="utf-8")
            os.replace(tmp, slot)
            return True
    except (TimeoutError, OSError):
        return False


def release_slot(slot: Path | None, slot_id: str | None = None) -> None:
    if slot is None:
        return
    try:
        with _slots_lock(slot.parent):
            if slot_id is not None:
                try:
                    owner = json.loads(slot.read_text(encoding="utf-8")).get("id")
                except (OSError, json.JSONDecodeError, AttributeError):
                    return
                if owner != slot_id:
                    return
            slot.unlink()
    except (TimeoutError, OSError):
        pass


def _active_slots_in(directory: Path, now: datetime.datetime, *, strict: bool = False) -> dict[Path, dict[str, Any]]:
    active = {}
    if strict:
        try:
            slots = sorted(path for path in directory.iterdir() if path.match("slot-*.json"))
        except FileNotFoundError:
            return active
    else:
        slots = sorted(directory.glob("slot-*.json"))
    for slot in slots:
        try:
            data = json.loads(slot.read_text(encoding="utf-8"))
        except FileNotFoundError:
            continue
        except ValueError:
            if strict:
                raise
            continue
        except OSError:
            if strict or directory == cloud_slots_dir():
                raise
            continue
        expires = _parse_ts(data.get("expires_at")) if isinstance(data, dict) else None
        if expires is None and strict:
            raise ValueError("reservation expiry is invalid")
        if expires and now < expires:
            active[slot] = data
    return active


def active_slots(now: datetime.datetime | None = None, *, strict: bool = False) -> list[dict[str, Any]]:
    return list(_active_slots_in(slots_dir(), now or _utcnow(), strict=strict).values())


def active_cloud_slots(now: datetime.datetime | None = None) -> list[dict[str, Any]]:
    return list(_active_slots_in(cloud_slots_dir(), now or _utcnow()).values())


def record_error(failure: dict[str, Any], model: str, now: datetime.datetime | None = None) -> None:
    if failure.get("kind") != "quota":
        return
    now = now or _utcnow()
    try:
        state_dir().mkdir(parents=True, exist_ok=True)
        (state_dir() / ERROR_STATE_FILE).write_text(
            json.dumps({"at": now.isoformat(), "model": model, "reason": failure.get("reason")}),
            encoding="utf-8",
        )
    except OSError:
        pass


def last_error(now: datetime.datetime | None = None) -> dict[str, Any] | None:
    now = now or _utcnow()
    path = state_dir() / ERROR_STATE_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    at = _parse_ts(data.get("at"))
    if at is None:
        return None
    data["age_seconds"] = round((now - at).total_seconds())
    return data


def usage(
    policy: dict[str, Any],
    now: datetime.datetime | None = None,
    agents: Any = _AGENTS_UNSET,
) -> dict[str, Any]:
    """Devin pool status without a network call (the run preflight does that).

    ``agents`` is the live agent list from the same snapshot ``usage.agents``
    reports. Explicit ``None`` means unknown and refuses admission; an omitted
    agent list is read through the shared host helper.

    Never raises: a malformed ``policy.devin`` must not take ``hx usage`` and
    ``hx route`` down for every other pool, so it reports status ``error``.
    """
    try:
        if agents is _AGENTS_UNSET:
            from hx.usage import live_members
            try:
                agents = live_members()
            except Exception:
                agents = None
        return _usage(policy, now or _utcnow(), agents)
    except Exception as exc:
        return {"provider": PROVIDER, "status": "error", "reason": f"policy.devin unreadable: {exc}", "tag": "unknown"}


def _usage(
    policy: dict[str, Any], now: datetime.datetime, agents: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    conf = settings(policy)
    usable = devin_usable(policy, now)
    promo = usable["promo"]
    error = last_error(now)
    slots = active_slots(now)
    live_now = live_sessions(agents)
    if live_now is not None:
        live_now = [
            {**session, "model": pane_model(session.get("name"))}
            for session in live_now
        ]
    max_concurrent = int(conf.get("max_concurrent", 1))
    unmapped = sorted({model_for_effort(e, policy) for e in DEFAULT_MODELS} - set(allowed_models(policy)))
    if not usable["usable"]:
        status, reason = "disabled", usable["reason"]
    elif max_concurrent < 1:
        status, reason = "disabled", "policy.devin.max_concurrent is below 1"
    elif devin_bin(policy) is None:
        status, reason = "disabled", "devin CLI not found"
    elif not worker_config_template(policy).exists():
        status, reason = "disabled", "worker config template missing"
    elif unmapped:
        status, reason = "disabled", f"policy.devin.models maps to ids outside allowed_models: {unmapped}"
    elif error and error.get("age_seconds", 10**9) < QUOTA_ERROR_WINDOW_S:
        status, reason = "exhausted", f"quota/rate-limit error {error['age_seconds']}s ago"
    elif live_now is None:
        status, reason = "busy", "live Devin pane data unknown; refusing new sessions"
    elif len(slots) + len(live_now) >= max_concurrent:
        used = len(slots) + len(live_now)
        if live_now:
            reason = f"{used}/{max_concurrent} devin sessions in use ({len(slots)} runs + {len(live_now)} live sessions)"
        else:
            reason = f"{len(slots)}/{max_concurrent} run slots in use"
        status = "busy"
    else:
        status, reason = "available", "free SWE-2.1 promotion active"
    return {
        "provider": PROVIDER,
        "status": status,
        "reason": reason,
        "tag": "measured",
        "promo": promo,
        "models": conf.get("models") or DEFAULT_MODELS,
        "active_runs": len(slots),
        "live_sessions": live_now,
        "reuse_available": status == "available" or (status == "busy" and live_now is not None),
        "max_concurrent": max_concurrent,
        "last_error": error,
    }


def parse_export(path: Path) -> dict[str, Any] | None:
    try:
        return _parse_export(json.loads(path.read_text(encoding="utf-8")))
    except Exception:
        return None


def _parse_export(document: Any) -> dict[str, Any]:
    agent_steps = [s for s in document.get("steps") or [] if isinstance(s, dict) and s.get("source") == "agent"]
    models: set[str] = set()
    rejected: list[str] = []
    tool_calls = 0
    final_message = ""
    for step in agent_steps:
        for key in (step.get("model_name"), (step.get("extra") or {}).get("generation_model")):
            if key:
                models.add(key)
        calls = {c.get("tool_call_id"): c for c in step.get("tool_calls") or [] if isinstance(c, dict)}
        tool_calls += len(calls)
        for obs in (step.get("observation") or {}).get("results") or []:
            content = str(obs.get("content") or "")
            if content.strip().lower().startswith(REJECTION_PREFIXES):
                call = calls.get(obs.get("source_call_id")) or {}
                rejected.append(f"{call.get('function_name', '?')} {json.dumps(call.get('arguments'))[:200]}")
        if (step.get("message") or "").strip():
            final_message = step["message"].strip()
    last = agent_steps[-1] if agent_steps else {}
    metrics = document.get("final_metrics") or {}
    prompt_tokens = int(metrics.get("total_prompt_tokens") or 0)
    output_tokens = int(metrics.get("total_completion_tokens") or 0)
    return {
        "session_id": document.get("session_id"),
        "agent_label": (document.get("agent") or {}).get("model_name"),
        "permission_mode": ((document.get("agent") or {}).get("extra") or {}).get("permission_mode"),
        "models": sorted(models),
        "agent_steps": len(agent_steps),
        "tool_calls": tool_calls,
        "rejected": rejected,
        # A finished run ends on a message-only step. Most working steps carry
        "ended_on_tool_call": bool(last.get("tool_calls")),
        "final_message": final_message,
        "tokens": {
            "total": prompt_tokens + output_tokens,
            "input": prompt_tokens,
            "output": output_tokens,
            "reasoning": 0,
            "cache_read": int(metrics.get("total_cached_tokens") or 0),
            "cache_write": 0,
        },
    }


def _mode_key(mode: Any) -> str:
    return re.sub(r"[^a-z]", "", str(mode or "").lower())


def detect_failure(
    parsed: dict[str, Any] | None,
    expected_model: str,
    exit_code: int | None,
    timed_out: bool,
    terminated: bool,
    output_text: str = "",
    classify=None,
    expected_mode: str | None = None,
    stop_reason: str | None = None,
) -> dict[str, Any] | None:
    failure = _detect_failure(
        parsed, expected_model, exit_code, timed_out, terminated, expected_mode, stop_reason
    )
    text = (output_text or "").strip()
    if failure and failure["kind"] in ("tool", "exit") and text and classify is not None and classify(text) == "quota":
        return {"kind": "quota", "reason": text[:300]}
    return failure


def _detect_failure(
    parsed: dict[str, Any] | None,
    expected_model: str,
    exit_code: int | None,
    timed_out: bool,
    terminated: bool,
    expected_mode: str | None,
    stop_reason: str | None = None,
) -> dict[str, Any] | None:
    if timed_out:
        if terminated:
            return {"kind": "tool", "reason": stop_reason or "timeout"}
        return {"kind": "tool", "reason": "termination-unconfirmed"}
    if parsed is None:
        if exit_code not in (None, 0):
            return {"kind": "exit", "reason": f"devin exited {exit_code}"}
        return {"kind": "tool", "reason": "no readable export (run did not start, or export malformed)"}
    wrong = [m for m in parsed["models"] if m != expected_model]
    if wrong:
        return {"kind": "model-mismatch", "reason": f"expected {expected_model}, export shows {wrong}"}
    mode = parsed.get("permission_mode")
    if expected_mode and mode and _mode_key(mode) != _mode_key(expected_mode):
        return {"kind": "policy", "reason": f"ran in permission mode {mode}, expected {expected_mode}"}
    if parsed["rejected"]:
        return {"kind": "tool", "reason": f"permission denied: {parsed['rejected'][0]}"}
    if exit_code not in (None, 0):
        return {"kind": "exit", "reason": f"devin exited {exit_code}"}
    if parsed["agent_steps"] == 0:
        return {"kind": "tool", "reason": "no agent turns"}
    if expected_model not in parsed["models"]:
        return {"kind": "model-mismatch", "reason": f"export does not name {expected_model}"}
    if parsed["ended_on_tool_call"] or not parsed["final_message"]:
        return {"kind": "tool", "reason": "run ended without a final answer"}
    return None


def pid_alive(pid: int) -> bool:
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return bool(ctypes.GetLastError() == 5)
        try:
            exit_code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return True
            return exit_code.value == 259
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def kill_tree(pid: int) -> bool:
    if sys.platform == "win32":
        try:
            result = spawn.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True, timeout=10)
        except Exception:
            return False
        return result.returncode == 0 or not pid_alive(pid)
    try:
        os.kill(pid, 9)
    except OSError:
        pass
    return not pid_alive(pid)


def new_slot_info(cwd: Path, title: str, model: str) -> dict[str, Any]:
    return {"id": uuid.uuid4().hex, "cwd": str(cwd), "title": title, "model": model, "hx_pid": os.getpid()}
