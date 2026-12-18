"""Shared helpers for the end-to-end data verification tests (re-check, held houses, counts, tasks)."""

import datetime
import json

from django.urls import reverse

from survey.models import Record
from verification.models import AGREEMENT, CHALLAN, CHALLAN_HOUSE
from verification.services import facts
from verification.tests.support import NOW
from verification.tests.test_views import ViewCase

PHOTO = "https://s3.ap-south-1.amazonaws.com/media/{}.jpg"
AGREEMENT_FRONT = "Photo of Agreement - Front"


class Base(ViewCase):
    """ViewCase (house 42, its toilet, challan 351 with house 42, a monitoring visit) plus helpers."""

    def json_of(self, response):
        return json.loads(response.content.decode("utf-8"))

    def as_user(self, user):
        self.client.force_login(user)

    def tabs(self, **query):
        return self.get_json("queue_json", **query)[1]["tabs"]

    def rows(self, tab=CHALLAN, status="todo", **query):
        return self.get_json("queue_json", tab=tab, status=status, **query)[1]["rows"]

    def item_data(self, item):
        return self.get_json("item_json", item.pk)[1]

    def new_challan_photo(self, name, uuid="ch-1", days=1):
        paper = Record.objects.get(external_id=uuid)
        self.replace(paper, facts.CHALLAN_PHOTO, PHOTO.format(name))
        return self.refresh(NOW + datetime.timedelta(days=days))

    def new_agreement_photo(self, name, house="hh-42", days=1):
        paper = Record.objects.get(external_id="toilet-" + house)
        self.replace(paper, AGREEMENT_FRONT, PHOTO.format(name))
        return self.refresh(NOW + datetime.timedelta(days=days))

    def verify_many(self, *items):
        body = {"items": [dict(id=item.pk, fingerprint=item.fingerprint, step_order=item.step_order, seen=[]) for item in items]}
        return self.json_of(self.post("verify_json", body))

    def page(self, **query):
        response = self.client.get(reverse("verification:tasks"), query)
        self.assertEqual(response.status_code, 200, query)
        return response.content.decode("utf-8")
