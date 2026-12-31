"""The one shape of every refusal the plugin understands: {"error": kind, ...}."""

from rest_framework.exceptions import APIException


class Refused(APIException):
    def __init__(self, status_code, kind, **extra):
        self.status_code = status_code
        self.kind = kind
        self.detail = dict(extra, error=kind)

    def __str__(self):
        return self.kind
