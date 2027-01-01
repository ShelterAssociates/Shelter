# Staff appraisal

Yearly appraisal inside the site: every person fills their own form, the seniors on their checking path mark it, and
management reads the results. App: `appraisal`, address `/appraisal/`, menu entry Tools > Staff appraisal.

## Who uses it

| Who | How they get in | What they can do |
| --- | --- | --- |
| Appraisal office (group "Appraisal office", and superusers) | Login of the site | People, questions, rounds, links, all results except their own |
| Management (group "Appraisal management") | Login of the site | Reads and exports all results except their own; changes nothing |
| Everybody on the staff list | Personal link and the password mailed by the office, or the login of the site | Own form, forms given to them to check, own earlier forms |
| Seniors with a login of the site | Login of the site | Also the results of the people below them |

- While a round runs, a senior never sees marks given above them, also when the path leaves them out.
- Nobody of the office changes their own form or its path, types a password for somebody who checks them, or changes the
  login on their own entry. Tie every login of the office and of management to its person on the staff list: that is how
  the site knows which form is their own.
- Whoever sets passwords could enter as somebody else. Each visit with a link is noted in that person's history.

`appraisal/access.py` is the only place that decides this. Every page is guarded there and `tests/test_access.py` walks
all addresses, so a new page without a guard fails the tests. Nothing is registered in Django admin.

## A round, step by step

1. **People**: name, level, team, groups, who they report to, personal email and personal mobile. One by one or from Excel.
2. **Levels and teams**: the order of the levels, and a checking path for a level, team or group if the usual way up does not fit.
3. **Questions**: parts, and who gets each part (everybody, a level, a level and above, a team, a group, a person). One by one
   or from Excel. A question can depend on earlier answers ("show only if").
4. **Rounds > New round**: days, the period in which papers are counted, and whether every answer locks at once.
5. Look at the list (who gets what, who checks), then **Start**. Questions and checking paths are copied to each form.
6. **Mail the links**. The first mail carries the link and a password; later ones only the link. The WhatsApp button opens
   WhatsApp with the message and link written; the password is never in it.
7. Follow the round on its page, send reminders, **Close**, then **Show results to staff** if wanted.

## The checking path

A path is a list of steps; the last one is final. A step is "so many levels above", "the nearest senior of a level" or a
named person. The nearest path counts: the person's own, then a group's (by name), the team's, the level's, else the
round's usual way up. Any number of steps from one to eight; levels can be left out and a senior in the middle can be final.

A change in the set-up never touches a running form. The round page lists the forms whose path would differ today and
applies it on request (not for a form whose path was changed by hand): steps already sent stay first, a senior who stays keeps unsent marks, unsent marks of a senior taken
off are removed (counted in the history), and without any step left the last one sent becomes final.

## Marks

Only seniors' marks count; the person's own answers stand beside them. For each question the highest senior who marked it
decides; one overall mark by the highest senior replaces the question marks. Mark % = marks given / most marks possible,
over the questions that show, count and were marked. Blank, hidden and "does not apply" questions are left out, never 0.
"Common %" uses only the parts that everybody gets, to compare people with different questions.

**Papers sent back**: challans and agreements filled under the person's AVNI name (set on the person's page) in the round's
period, and how many the data team rejected at least once. Counted from the first day checking was on for a city. Shown
beside the marks and never part of them. The figures are kept with a form when it is finished.

## Links and passwords

- The link's secret is worked out from `SECRET_KEY` and stands after `#`, so it reaches no server log. It opens only a
  page that asks for the password. Changing `SECRET_KEY` ends all links.
- The password is set by the office: made by the site or typed. Only its hash is stored (`appraisal.models.Password`). It is
  separate from the login of the site: it never changes, reveals or stands in for it, and a link visit has no site rights.
- Five wrong tries stop that person for 15 minutes. A new password ends open visits. A changed personal email ends the
  links and the password; a changed mobile does not. A visit ends after 30 minutes without a press; saved answers stay.
- `shelter/middleware.py` masks every posted or asked value under `/appraisal/` in the request log.
- Mails go through the job `appraisal_mails` (queue). With `DEBUG` on they go only to the `dev_redirect` address.

## Setting up a server

1. `python manage.py makemigrations appraisal && python manage.py migrate appraisal`
2. In the deploy menu: `appraisal-groups` (the two user groups), `notification-config` (the mail job) and `menu-seed` (the
   menu entry). All three are safe to run again.
3. In admin, add people to the groups "Appraisal office" and "Appraisal management".
4. `BASE_APP_URL` must be the public address of the site, because the links in the mails use it.

To try it on an empty test database with `DEBUG` on: `python manage.py seed_appraisal --example` (made-up people only).

## Adding later

Answers of colleagues (a wider 360): a `Review` is one writer on one form; give colleagues their own steps outside the
checking path and add them to `access.review_for`. An official WhatsApp service: replace `mail.whatsapp` by a sender and
call it from `mail.run`.

Tests: `python manage.py test appraisal --settings=shelter.test_settings`.
