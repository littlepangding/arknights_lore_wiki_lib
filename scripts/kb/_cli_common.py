"""Shared helpers for the KB CLI scripts. Internal — not part of the
public surface."""

from __future__ import annotations

import sys

from libs.kb import query


def resolve_name_or_exit(name: str, kb: query.KB, prog: str) -> str:
    """Resolve `name` through the entity registry and return the
    entity_id. On ambiguity, write candidates (with their entity types
    + display names) to stderr and exit 2 — the convention every KB CLI
    that takes a free-form name uses, so calling skills can branch on
    exit code. Missing → exit 1 with a short error.

    Centralizes the three-CLI copy of this logic (`kb.lookup`,
    `kb.audit_claim --name`, `kb.source_pack --name`).
    """
    r = query.resolve_name(kb, name)
    if r.kind == "resolved":
        return r.entity_id
    if r.kind == "ambiguous":
        sys.stderr.write(f"{prog}: {name!r} is ambiguous; pick one and rerun:\n")
        for cid in r.candidates:
            row = kb.entities_by_id.get(cid) or {}
            sys.stderr.write(
                f"  {cid}  ({row.get('entity_type', '?')}: "
                f"{row.get('name', '?')})\n"
            )
        sys.exit(2)
    # missing
    sys.exit(f"{prog}: {name!r} not found in entity registry")
