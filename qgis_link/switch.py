from django.conf import settings


def enabled():
    """Off until a server's local_settings.py sets QGIS_ENABLED = True."""
    return bool(settings.QGIS_ENABLED)
