"""Challans that still name a house whose material was shifted to another house (the page "Shifted houses").

    python manage.py shifted_challans --list                    every line, worked out from the copy; writes nothing
    python manage.py shifted_challans --apply --user <name>     change the challans of the lines without any doubt, as that user

--slum <id> keeps either to one slum. Changes go through the desk's checked and logged save, so with
SANITATION_DESK_WRITES_ENABLED off --apply is a dry run.
"""

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from sanitation_desk import permissions
from sanitation_desk.services import days, register, rule_history, safe_write, shifted_challans


class Command(BaseCommand):
    help = "List the challans that name a house whose material was shifted, or change the ones without any doubt."

    def add_arguments(self, parser):
        action = parser.add_mutually_exclusive_group(required=True)
        action.add_argument("--list", action="store_true", help="Print every line. Nothing is written.")
        action.add_argument("--apply", action="store_true", help="Change the challans of the lines without any doubt.")
        parser.add_argument("--user", default="", help="With --apply: the username the changes are logged under.")
        parser.add_argument("--slum", type=int, default=None, help="Only this slum (its id).")

    def handle(self, *args, **options):
        slum_ids = None if options["slum"] is None else [options["slum"]]
        if options["list"]:
            return self.show(slum_ids)
        user = get_user_model().objects.filter(username=options["user"], is_active=True).first() if options["user"] else None
        if user is None or not permissions.can_save(user):
            raise CommandError("Give --user: an administrator or a member of the group \"{}\".".format(permissions.EDITOR_GROUP))
        notice = rule_history.notice(register.FORM_UUID)
        if notice:
            raise CommandError(notice + " Nothing was changed.")
        if not safe_write.writes_enabled():
            self.stdout.write("Dry run: SANITATION_DESK_WRITES_ENABLED is off, so nothing is sent to AVNI.")
        shifted_challans.refresh(slum_ids)
        counts = shifted_challans.apply_certain(user, slum_ids, tell=self.told)
        self.stdout.write(", ".join("{}: {}".format(state, count) for state, count in sorted(counts.items())) or "Nothing to change.")

    def show(self, slum_ids):
        ready = total = 0
        for slum in shifted_challans.slums_to_read(slum_ids):
            for line in shifted_challans.propose(slum):
                total, ready = total + 1, ready + (not line["reason"])
                self.stdout.write("{} | challan {} of {} | {} | {} -> {} | shifted {} | {}".format(
                    slum.name, line["challan_number"] or "-", days.show(line["challan_day"]) or "-", line["phase"], line["giver_number"],
                    ", ".join(house["number"] for house in line["receivers"]) or "outside the slum", days.show(line["shifted_on"]) or "-",
                    line["reason"] or ("can be changed" if line["without_doubt"] else "can be changed by button")))
        self.stdout.write("{} line{}, {} can be changed.".format(total, "" if total == 1 else "s", ready))

    def told(self, row, result):
        self.stdout.write("{} | challan {} | {} | {}{}".format(row.slum.name, row.challan_number, shifted_challans.words({
            "giver_number": row.giver_number, "receivers": row.receivers, "phase": row.phase, "shifted_on": row.shifted_on}),
            result["state_label"], ": " + result["message"] if result["message"] else ""))
