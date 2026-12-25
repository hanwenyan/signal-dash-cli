"""Read-only comparison with curated defaults; never serialize private sources."""
from __future__ import annotations

IDENTITY_FIELDS = ("type", "url", "provider", "author", "cik", "forms", "limit")


def audit_sources(configured: list[dict[str, str]], shared: list[dict[str, str]]) -> dict[str, object]:
    """Compare validated configs by ID without exposing URLs or private fields.

    Missing defaults are optional, not errors. Custom source IDs/titles, contact,
    mail queries, paths, and endpoint values must not enter a shareable report.
    """
    active = {source["id"]: source for source in configured}
    reference_ids = {source["id"] for source in shared}
    missing, overrides = [], []
    for reference in shared:
        identity = reference["id"]
        summary = {key: reference[key] for key in ("id", "title", "type")}
        if identity not in active:
            missing.append(summary)
        else:
            changed = [field for field in IDENTITY_FIELDS
                       if reference.get(field, "") != active[identity].get(field, "")]
            if changed:
                overrides.append({**summary, "different_fields": changed})
    return {
        "configured_sources": len(configured), "shared_sources": len(shared),
        "shared_ids_present": len(shared) - len(missing),
        "custom_sources": sum(identity not in reference_ids for identity in active),
        "missing_optional_shared_sources": missing, "configured_identity_overrides": overrides,
        "scope": "Configuration comparison only. No network, authentication, cache, or credential access. "
                 "Local overrides are preserved; missing defaults may be intentional. This does not prove topic coverage.",
    }
