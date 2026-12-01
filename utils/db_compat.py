"""Production runs PostgreSQL 9.3 under Django 3.0, which assumes 9.5+ (see docs/slum-data-versions.md)."""

from django.db.backends.signals import connection_created
from django.dispatch import receiver

ON_CONFLICT_SINCE = 90500


@receiver(connection_created)
def match_server_features(sender, connection, **kwargs):
    """Before 9.5 there is no INSERT ... ON CONFLICT, so many-to-many saves must not use it."""
    if connection.vendor == "postgresql" and connection.pg_version < ON_CONFLICT_SINCE:
        connection.features.supports_ignore_conflicts = False
