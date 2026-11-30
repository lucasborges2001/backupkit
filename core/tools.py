from __future__ import annotations

import shutil
import sys

TOOL_PROVIDERS = {
    "mysql_dump_client": ["mysqldump"],
    "mysql_query_client": ["mysql"],
    "mariadb_dump_client": ["mariadb-dump"],
    "mariadb_query_client": ["mariadb"],
    "gzip_provider": ["gzip"],
    "hash_provider": ["sha256sum"] if sys.platform != 'win32' else ["powershell", "pwsh"],
}


def resolve_tool(tool_id: str):
    candidates = TOOL_PROVIDERS.get(tool_id, [tool_id])
    for candidate in candidates:
        resolved = shutil.which(candidate)
        if resolved:
            return resolved
    return None


def mysql_client_family(policy: dict) -> str:
    from core.config import deep_get
    family = deep_get(policy, 'resource.connection.client_family', 'mysql')
    if family not in ('mysql', 'mariadb'):
        raise ValueError('resource.connection.client_family must be mysql or mariadb')
    return family


def mysql_tool_id(policy: dict, role: str) -> str:
    if role not in ('query', 'dump'):
        raise ValueError('unsupported MySQL client role')
    return f'{mysql_client_family(policy)}_{role}_client'


def mysql_dump_options(policy: dict) -> list[str]:
    options = ['--single-transaction', '--quick', '--routines', '--triggers',
               '--events', '--hex-blob', '--no-tablespaces']
    if mysql_client_family(policy) == 'mysql':
        options.append('--set-gtid-purged=OFF')
    return options
