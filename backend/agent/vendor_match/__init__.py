"""Vendor matching for bulk upload: deterministic lookups first, the vendor agent when needed."""
from agent.vendor_match.resolver import gather_facts, public_facts, resolve_vendor

__all__ = ["gather_facts", "public_facts", "resolve_vendor"]
