"""Explicit fictional-fixture operations for a guarded disposable PostgreSQL target."""
import argparse
import json
from pathlib import Path

from .domain import initial
from .pg_config import REVISION
from .postgres import PostgresStore


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="operation", required=True)
    seed = commands.add_parser("seed", help="Import fictional fixtures into an empty scoped workspace only")
    seed.add_argument("--empty", action="store_true")
    seed.add_argument("--at", type=int, help="Explicit test instant in epoch milliseconds")
    fixture = commands.add_parser("import", help="Import a serialized fictional snapshot without renewing its lifetime")
    fixture.add_argument("path", type=Path)
    fixture.add_argument("--fictional", action="store_true", required=True, help="Confirm this file is fictional test data")
    args = parser.parse_args()
    store = PostgresStore.from_environment()
    try:
        state = (initial(real=args.at, seed=not args.empty) if args.operation == "seed"
                 else json.loads(args.path.read_text(encoding="utf-8")))
        result = store.import_fixture(state)
        print(json.dumps({"ok": True, "schema_revision": REVISION, "tickets": len(result["tickets"])}))
    finally:
        store.close()


if __name__ == "__main__":
    main()
