"""Material Delivery Register challans -> the survey store (read by the new mastersheet and data verification)."""

from avni.provider import DELIVERY_REGISTER as SUBJECT_TYPE
from survey import connector


def sync_deliveries(from_date=None):
    return connector.sync_kind("subject", SUBJECT_TYPE, from_date=from_date)
