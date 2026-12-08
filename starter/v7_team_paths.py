"""Explicit file settings for team integration staging.

No DB target, authorization, or inference policy is changed here. File path
overrides are trusted operator environment settings, not HTTP input. The
existing signed relation artifact still binds the original bridge bytes.
"""
import os
from pathlib import Path

HOME=Path.home()
# This is the service account's home on Linux, not a developer's Mac home.
# Keep the bridge's current protected artifact boundary until the signed
# GB artifact is explicitly migrated and revalidated.
AUDIT=HOME/"aegis_private_audit"


def path(name, default=None, *, protected=False):
    raw=os.getenv(name)
    if raw is None or not raw.strip():
        value=default
    else:
        value=Path(raw).expanduser()
    if value is None:
        return None
    value=Path(value)
    if not value.is_absolute():
        raise RuntimeError("V7_ASSET_ABSOLUTE_PATH:"+name)
    if protected and not value.resolve().is_relative_to(AUDIT.resolve()):
        raise RuntimeError("V7_ASSET_OUTSIDE_PROTECTED_ROOT:"+name)
    return value


def configure_paths(args, *, relation=False):
    """Override only explicitly set paths. Preserve existing local defaults."""
    for field,var,protected in (
        ("documents","AEGIS_V7_DOCUMENTS",False),
        ("model_dir","AEGIS_V7_MODEL_DIR",False),
        ("snapshot","AEGIS_V7_SNAPSHOT",True),
        ("embedding_cache","AEGIS_V7_EMBEDDING_CACHE",True),
    ):
        if hasattr(args,field):
            setattr(args,field,path(var,getattr(args,field),protected=protected))
    if relation:
        for field,var,protected in (
            ("source","AEGIS_V7_RELATION_SOURCE",False),
            ("data","AEGIS_V7_RELATION_PAYLOAD",False),
            ("checkpoint","AEGIS_V7_F2_CHECKPOINT",False),
            ("cache","AEGIS_V7_RELATION_CACHE",True),
            ("root","AEGIS_V7_RELATION_DATA_ROOT",False),
            ("gb_artifact","AEGIS_V7_GB_ARTIFACT",True),
        ):
            if hasattr(args,field):
                setattr(args,field,path(var,getattr(args,field),protected=protected))
    return args
