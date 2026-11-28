"""
Multiprocess-safe PostgreSQL logging handler for the `locus` audit logger.
Replaces the unsafe multi-worker RotatingFileHandler so multiple Gunicorn
workers can safely record geofence unlocks, tag activity, and admin actions.
"""

import logging
import threading

from django.apps import apps
from django.conf import settings
from django.db import DatabaseError, connection

_local = threading.local()


class DatabaseAuditLogHandler(logging.Handler):
    """Persists `locus` log records into the `core.AuditLog` PostgreSQL table."""

    def __init__(self, max_rows: int = 5000, prune_every: int = 100):
        super().__init__()
        self.max_rows = max_rows
        self.prune_every = prune_every
        self._write_count = 0

    def emit(self, record: logging.LogRecord) -> None:
        if getattr(_local, "emitting", False):
            return
        if not apps.ready:
            return
        if not getattr(settings, "AUDIT_LOG_DB_ENABLED", True):
            return

        _local.emitting = True
        try:
            # Never issue queries if the active transaction is already marked for rollback
            if connection.in_atomic_block and connection.needs_rollback:
                return

            from core.models import AuditLog

            AuditLog.objects.create(
                level=record.levelname[:16],
                logger_name=record.name[:64],
                message=record.getMessage(),
            )

            self._write_count += 1
            if self.max_rows > 0 and self._write_count % self.prune_every == 0:
                cutoff = (
                    AuditLog.objects.order_by("-id")
                    .values_list("id", flat=True)[self.max_rows : self.max_rows + 1]
                )
                cutoff_list = list(cutoff)
                if cutoff_list:
                    AuditLog.objects.filter(id__lte=cutoff_list[0]).delete()
        except (DatabaseError, Exception):
            # Never let audit logging break application requests or migrations
            pass
        finally:
            _local.emitting = False
