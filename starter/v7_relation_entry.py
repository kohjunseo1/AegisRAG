"""Canonical CLI for the two byte-frozen, integrity-bound legacy modules."""
import sys
from .v7_relation_assets import RELATION_SOURCE, relation_payload, verify_assets


def main():
    if len(sys.argv)<2 or sys.argv[1] not in ("raw-ingestion","bridge"):
        raise SystemExit("Usage: python -m starter.v7_relation_entry {raw-ingestion|bridge} [existing arguments]")
    mode=sys.argv[1]; args=sys.argv[2:]
    # Canonical CLI does not permit replacing the validated source with a scratch directory.
    if any(x=="--source" or x.startswith("--source=") for x in args):
        raise SystemExit("Use the Git-owned relation source; --source is not accepted here")
    if "--help" not in args and "-h" not in args and "--self-test" not in args:
        verify_assets()
    if not any(x=="--data" or x.startswith("--data=") for x in args):
        args=["--data",str(relation_payload()),*args]
    sys.argv=[sys.argv[0],"--source",str(RELATION_SOURCE),*args]
    if mode=="raw-ingestion":
        from .v7_raw_ingestion import main as run
    else:
        from .v7_reer_bridge import main as run
    run()


if __name__=="__main__":main()
