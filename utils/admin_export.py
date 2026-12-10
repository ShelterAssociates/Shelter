"""Excel download for every admin list page: the "Download selected as Excel" action.

Registered site-wide in shelter/urls.py. The columns are the list page's own
(`list_display`); a ModelAdmin can set `export_fields` to give the sheet more.
"""

import datetime
import html
import json
import logging
from decimal import Decimal

from django.contrib.admin.utils import label_for_field, lookup_field
from django.core.exceptions import ObjectDoesNotExist
from django.http import HttpResponse
from django.utils import timezone
from django.utils.html import strip_tags
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

logger = logging.getLogger(__name__)

XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
SHEET_TITLE_LIMIT = 31


def export_columns(model_admin, request):
    names = getattr(model_admin, "export_fields", None) or model_admin.get_list_display(request)
    return [name for name in names if name != "action_checkbox"]


def cell_value(model_admin, obj, name):
    """One sheet value: numbers stay numbers, choices show their label, everything else is text."""
    try:
        field, attr, value = lookup_field(name, obj, model_admin)
    except (AttributeError, ObjectDoesNotExist):
        return ""
    if field is not None and field.flatchoices:
        value = dict(field.flatchoices).get(value, value)
    if value is None:
        return ""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime.datetime):
        return timezone.make_naive(value, timezone.get_current_timezone()) if timezone.is_aware(value) else value
    if isinstance(value, (datetime.date, datetime.time)):
        return value
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, default=str, sort_keys=True)
    return html.unescape(strip_tags(str(value)))


def text_cell(sheet, value):
    """Text always stays text: a value starting with = is a string, never a formula."""
    cell = WriteOnlyCell(sheet, ILLEGAL_CHARACTERS_RE.sub("", value))
    cell.data_type = "s"
    return cell


def sheet_cell(sheet, value):
    return text_cell(sheet, value) if isinstance(value, str) else value


def export_selected_xlsx(model_admin, request, queryset):
    meta = model_admin.model._meta
    names = export_columns(model_admin, request)
    workbook = Workbook(write_only=True)
    sheet = workbook.create_sheet(title=str(meta.verbose_name_plural)[:SHEET_TITLE_LIMIT].replace("/", "-"))
    sheet.append([text_cell(sheet, str(label_for_field(name, model_admin.model, model_admin)).capitalize())
                  for name in names])
    count = 0
    for obj in queryset.iterator():
        sheet.append([sheet_cell(sheet, cell_value(model_admin, obj, name)) for name in names])
        count += 1

    stamp = timezone.localtime().strftime("%Y%m%d_%H%M")
    response = HttpResponse(content_type=XLSX_TYPE)
    response["Content-Disposition"] = 'attachment; filename="{}_{}_{}.xlsx"'.format(meta.app_label, meta.model_name, stamp)
    workbook.save(response)
    logger.info("admin export: %s exported %d %s.%s rows", request.user.get_username(), count, meta.app_label, meta.model_name)
    return response


export_selected_xlsx.short_description = "Download selected as Excel"
export_selected_xlsx.allowed_permissions = ("view", "change")  # anyone who can see the list
