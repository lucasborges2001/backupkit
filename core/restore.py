from __future__ import annotations

import re
import secrets
from datetime import datetime, timezone


def utc_restore_slug() -> str:
    return datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')


def build_restore_database_name(project: str, resource: str, prefix: str, timestamp_slug: str | None = None) -> str:
    if not isinstance(prefix, str) or not re.fullmatch(r'[a-zA-Z][a-zA-Z0-9_]{0,15}', prefix):
        raise ValueError('restore database prefix must be 1-16 safe identifier characters')
    slug = timestamp_slug or utc_restore_slug()
    if not re.fullmatch(r'[a-zA-Z0-9_]+', slug):
        raise ValueError('invalid restore timestamp')
    safe_project = re.sub(r'[^a-zA-Z0-9_]', '_', project).strip('_') or 'project'
    safe_resource = re.sub(r'[^a-zA-Z0-9_]', '_', resource).strip('_') or 'resource'
    suffix = '_' + secrets.token_hex(8)
    base = f"{prefix}_{safe_project}_{safe_resource}_{slug}".lower()
    return base[:64 - len(suffix)] + suffix
