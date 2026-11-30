from __future__ import annotations

import shutil
import socket
import tempfile
from pathlib import Path

from core.config import deep_get
from core.fs import FilesystemSafetyError, ensure_private_directory
from core.lock import FileLock
from core.result import CheckResult, RunReport
from core.tools import resolve_tool, mysql_client_family, mysql_tool_id
from core.sql_validators import load_validators_from_policy, validate_readonly_sql, ValidatorConfigError


MYSQL_RESTORE_TEST_REQUIRED_PATHS = [
    "resource.connection.host",
    "resource.connection.port",
    "resource.connection.username",
]

UNSUPPORTED_ARTIFACT_FIELDS = (
    "verify_path",
    "verify_metadata_path",
)


def required_paths_for_resource(resource_type: str, command: str):
    base = [
        "project.name",
        "resource.name",
        "resource.type",
        "artifact.output_dir",
        "prechecks.require_free_space_mb",
    ]
    if command in {"precheck", "backup"} and resource_type == "mysql":
        base += [
            "resource.connection.host",
            "resource.connection.port",
            "resource.connection.database",
            "resource.connection.username",
        ]
    if command == 'restore-test' and resource_type == 'mysql':
        base += MYSQL_RESTORE_TEST_REQUIRED_PATHS
    if command in {"precheck", "backup"} and resource_type == "filesystem":
        base.append("resource.source_dir")
    if command in {"precheck", "backup"} and resource_type == "influxdb2":
        base += ["resource.connection.host", "resource.connection.org"]
    return base


def validate_required_config(config: dict, report: RunReport, command: str):
    policy = config["policy"]
    resource_type = deep_get(policy, "resource.type")
    missing = [path for path in required_paths_for_resource(resource_type, command) if deep_get(policy, path) in (None, "")]
    if resource_type == 'mysql':
        try:
            mysql_client_family(policy)
        except ValueError as exc:
            missing.append(str(exc))
    artifact_cfg = policy.get("artifact", {})

    unsupported = [
        f"artifact.{field}"
        for field in UNSUPPORTED_ARTIFACT_FIELDS
        if field in artifact_cfg
    ]
    if unsupported:
        report.add(CheckResult(
            "core.config.unsupported",
            "ERROR",
            "blocking",
            "Unsupported policy fields: "
            + ", ".join(unsupported)
            + "; use artifact.path and artifact.metadata_path",
        ))

    if 'relocation' in artifact_cfg and (resource_type != 'mysql' or command not in ('verify-artifact', 'restore-test')):
        report.add(CheckResult('core.config.unsupported', 'ERROR', 'blocking',
                               'artifact.relocation is supported only for SQL verify-artifact and restore-test'))
    if command in {"verify-artifact", "restore-test"} and not (artifact_cfg.get("path") or artifact_cfg.get("metadata_path")):
        missing.append("artifact.path|artifact.metadata_path")
    if command in {'precheck', 'backup', 'restore-test'} and resource_type == 'mysql':
        if not config.get('env', {}).get('MYSQL_PASSWORD'):
            missing.append('env.MYSQL_PASSWORD')
    if command == 'restore-test' and resource_type == 'mysql':
        restore_cfg = policy.get('restore_test', {})
        if not isinstance(restore_cfg.get('critical_tables', []), list):
            missing.append('restore_test.critical_tables(list)')
        if restore_cfg.get('smoke_queries') is not None and not isinstance(restore_cfg.get('smoke_queries'), list):
            missing.append('restore_test.smoke_queries(list)')
        elif isinstance(restore_cfg.get('smoke_queries'), list):
            for index, sql in enumerate(restore_cfg.get('smoke_queries'), start=1):
                try:
                    validate_readonly_sql(str(sql), context=f'restore_test.smoke_queries[{index}]')
                except ValidatorConfigError as exc:
                    missing.append(f'restore_test.smoke_queries(valid): {exc}')
        if restore_cfg.get('validators') is not None and not isinstance(restore_cfg.get('validators'), list):
            missing.append('restore_test.validators(list)')
        elif isinstance(restore_cfg.get('validators'), list):
            try:
                load_validators_from_policy(restore_cfg.get('validators'))
            except ValidatorConfigError as exc:
                missing.append(f'restore_test.validators(valid): {exc}')
    if resource_type in {"filesystem", "influxdb2"}:
        if deep_get(policy, "retention.enabled", False):
            missing.append("retention.enabled(false_for_filesystem)")
        if command == "restore-test":
            rules = policy.get("restore_test", {}) or {}
            if (not isinstance(rules, dict) or any(value not in (None, [], "", {}) for value in rules.values())):
                missing.append("restore_test(options_not_supported_for_this_adapter)")
    if missing:
        report.add(CheckResult("core.config.required", "ERROR", "blocking", f"Missing required policy fields: {', '.join(missing)}"))
    else:
        report.add(CheckResult("core.config.required", "OK", "blocking", "Required policy fields present"))


def validate_output_dir(config: dict, report: RunReport):
    out_dir = Path(deep_get(config["policy"], "artifact.output_dir"))
    try:
        resolved = ensure_private_directory(out_dir)
        with tempfile.NamedTemporaryFile(dir=resolved, delete=True) as _:
            pass
        report.add(CheckResult(
            "core.output_dir.writable",
            "OK",
            "blocking",
            f"Output dir private and writable: {resolved}",
        ))
    except (OSError, FilesystemSafetyError) as exc:
        report.add(CheckResult(
            "core.output_dir.writable",
            "ERROR",
            "blocking",
            f"Output dir unsafe or not writable: {exc}",
        ))


def validate_free_space(config: dict, report: RunReport):
    out_dir = Path(deep_get(config["policy"], "artifact.output_dir"))
    required_mb = int(deep_get(config["policy"], "prechecks.require_free_space_mb", 0) or 0)
    warn_below = int(deep_get(config["policy"], "prechecks.warn_free_space_below_mb", 0) or 0)
    usage = shutil.disk_usage(out_dir)
    free_mb = usage.free // (1024 * 1024)
    if free_mb < required_mb:
        report.add(CheckResult("core.free_space", "ERROR", "blocking", f"Free space {free_mb} MB below required {required_mb} MB", {"free_mb": free_mb}))
    elif warn_below and free_mb < warn_below:
        report.add(CheckResult("core.free_space", "WARN", "warning", f"Free space low: {free_mb} MB", {"free_mb": free_mb}))
    else:
        report.add(CheckResult("core.free_space", "OK", "blocking", f"Free space OK: {free_mb} MB", {"free_mb": free_mb}))


def validate_tools(config: dict, report: RunReport):
    tool_ids = deep_get(config["policy"], "prechecks.require_tools", []) or []
    missing = []
    resolved = {}
    for tool_id in tool_ids:
        resolved_id = tool_id
        if deep_get(config["policy"], "resource.type") == "mysql" and tool_id in ("mysql_query_client", "mysql_dump_client"):
            resolved_id = mysql_tool_id(config["policy"], "query" if tool_id == "mysql_query_client" else "dump")
        path = resolve_tool(resolved_id)
        if not path:
            missing.append(tool_id)
        else:
            resolved[tool_id] = path
    if missing:
        report.add(CheckResult("core.tools.available", "ERROR", "blocking", f"Missing required tools: {', '.join(missing)}"))
    else:
        report.add(CheckResult("core.tools.available", "OK", "blocking", "Required tools available", resolved))


def acquire_lock(config: dict, report: RunReport):
    lock_dir = Path(deep_get(config["policy"], "runtime.lock_dir", ".backupkit/locks"))
    lock_name = f"{deep_get(config['policy'], 'project.name', 'project')}-{deep_get(config['policy'], 'resource.name', 'resource')}.lock"
    lock = FileLock(lock_dir / lock_name)
    try:
        lock.acquire()
        report.add(CheckResult("core.lock.available", "OK", "blocking", f"Lock acquired: {lock.path}"))
        return lock
    except FileExistsError:
        report.add(CheckResult("core.lock.available", "ERROR", "blocking", f"Lock already exists: {lock.path}"))
        return None
    except Exception as exc:
        report.add(CheckResult("core.lock.available", "ERROR", "blocking", f"Lock failure: {exc}"))
        return None


def tcp_connectivity(host: str, port: int, timeout: int):
    with socket.create_connection((host, port), timeout=timeout):
        return True
