"""Explicit import and allocation-statistics commands; no automatic database writes."""
import argparse
import asyncio
import json
from datetime import datetime, timedelta, timezone

from .bank import BANK_PATHS, DEFAULT_BANK, VERSION, QuestionnaireError, read_bank


async def run(args):
    from pymongo import AsyncMongoClient
    from app.config import MONGODB_URI, MONGODB_DB_NAME, MONGODB_TIMEOUT_MS
    from .repository import import_bank, distribution

    client = AsyncMongoClient(MONGODB_URI, serverSelectionTimeoutMS=MONGODB_TIMEOUT_MS,
                              timeoutMS=MONGODB_TIMEOUT_MS, tz_aware=True)
    try:
        db = client[MONGODB_DB_NAME]
        if args.command == "import":
            path = args.file or BANK_PATHS.get(args.version, DEFAULT_BANK)
            result = await import_bank(db, read_bank(path), args.version)
        else:
            since = datetime.now(timezone.utc) - timedelta(days=args.days) if args.days else None
            result = await distribution(db, args.version, since)
        print(json.dumps({"database": MONGODB_DB_NAME, **result}, ensure_ascii=False, indent=2))
    finally:
        await client.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    imp = sub.add_parser("import", help="Import an immutable bank version")
    imp.add_argument("--file", help="Defaults to bundled bank for the selected version")
    stats = sub.add_parser("stats", help="Read allocation distribution")
    stats.add_argument("--days", type=int, help="Report only the last N days")
    for command in (imp, stats):
        command.add_argument("--version", type=int, default=VERSION)
    args = parser.parse_args()
    if args.version < 1 or (getattr(args, "days", None) is not None and args.days < 1):
        parser.error("version and days must be positive integers")
    try:
        asyncio.run(run(args))
    except QuestionnaireError as exc:
        parser.exit(1, f"Questionnaire error: {exc}\n")


if __name__ == "__main__":
    main()
