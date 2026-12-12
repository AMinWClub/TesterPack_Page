"""Structured, token-free events for the production pack matcher."""
import json
import logging
from datetime import datetime, timezone
from time import monotonic

from bson import ObjectId

from . import pack_allocation, pack_matching


# The Uvicorn and Gunicorn Uvicorn-worker error handlers already carry INFO to
# the service log. The child logger also works with ordinary Python handlers.
logger = logging.getLogger("uvicorn.error.pack_matcher")


class MatcherEvents:
    def __init__(self, selection, started):
        matcher = selection.get("matcher", {})
        selection_id = selection.get("_id")
        allocation_version = matcher.get("allocation_version")
        if matcher.get("status") != "completed":
            allocation_version = pack_allocation.VERSION
        self.started = started
        self.stage = "validation"
        self.fields = {
            "selection_id": str(selection_id) if isinstance(selection_id, ObjectId) else None,
            "matcher_version": matcher.get("version", pack_matching.VERSION),
            "mapping_version": matcher.get("mapping_version", (matcher.get("profile") or {}).get("mapping_version")),
            "pack_version": matcher.get("pack_version"),
            "allocation_version": allocation_version,
            "required_capacity": selection.get("matcher_count"),
        }

    def reused(self, selection):
        self.stage = selection["flow_stage"]
        matcher = selection.get("matcher", {})
        for key in ("informative_signal_count", "effective_group_count", "matched_pack_id",
                    "allocated_pack_id", "pack_score", "fallback_reasons"):
            if key in matcher:
                self.fields[key] = matcher[key]
        if "substitutions" in matcher:
            self.fields["substitution_count"] = len(matcher["substitutions"])
        self.emit("matcher_result_reused")

    def emit(self, event, level=logging.INFO, *, error_code=None, exception=None):
        if not logger.isEnabledFor(level):
            return
        record = {
            **self.fields,
            "timestamp": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "event": event,
            "stage": self.stage,
            "duration_ms": round((monotonic() - self.started) * 1000, 2),
        }
        if error_code is not None:
            record["error_code"] = error_code
        if exception is not None:
            record["exception_type"] = type(exception).__name__
        # JSON survives text-only service formatters. LogRecord extras allow
        # configured structured formatters to access the same typed fields.
        logger.log(level, "%s", json.dumps(record, separators=(",", ":")), extra=record)
