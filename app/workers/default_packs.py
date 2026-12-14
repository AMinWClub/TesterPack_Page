"""Explicit default-pack validation, publication and inspection. No worker auto-import."""
import argparse
import asyncio
import json

from pymongo import AsyncMongoClient
from pymongo.errors import PyMongoError

from app.services import default_packs
from app.services.auto_tester import AutoSelectionError


async def run(args):
    if args.validate:
        return default_packs.read_seed(args.validate)
    doc = default_packs.read_seed(args.source) if args.source else None
    from app.config import MONGODB_DB_NAME, MONGODB_TIMEOUT_MS, MONGODB_URI
    async with AsyncMongoClient(MONGODB_URI, timeoutMS=MONGODB_TIMEOUT_MS, tz_aware=True,
                                serverSelectionTimeoutMS=MONGODB_TIMEOUT_MS) as client:
        db = client[MONGODB_DB_NAME]
        if doc is None:
            return await default_packs.effective(db)
        created = await default_packs.publish(db, doc)
        return {"version": doc["version"], "created": created}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--validate", metavar="FILE", help="Validate offline")
    modes.add_argument("--import", dest="source", metavar="FILE", help="Publish an immutable version")
    modes.add_argument("--inspect", action="store_true", help="Print currently effective snapshot")
    args = parser.parse_args()
    try:
        result = asyncio.run(run(args))
    except AutoSelectionError as exc:
        parser.exit(1, f"{exc}\n")
    except (OSError, KeyError, ValueError, PyMongoError) as exc:
        parser.exit(1, f"Default pack command failed ({type(exc).__name__})\n")
    print(json.dumps(result, default=str, indent=2))


if __name__ == "__main__":
    main()
