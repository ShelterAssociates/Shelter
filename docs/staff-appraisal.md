# Staff appraisal

Yearly 360 appraisal inside the site: every person fills their own form, the seniors on their checking path mark it,
colleagues below and on the same level give feedback without their name, and management reads the results. App: `appraisal`, address `/appraisal/`, menu entry Tools > Staff appraisal.

## Who uses it

| Who | How they get in | What they can do |
| --- | --- | --- |
| Appraisal office (appraisal access "Runs the appraisal and sees everything") | Login of the site | People, questions, evaluations, links, all results except their own |
| Management (appraisal access "Only reads and exports results") | Login of the site | Reads and exports all results except their own; changes nothing |
| Everybody on the staff list | Personal link and the password mailed by the office, or the login of the site | Own form, forms given to them to check, feedback about colleagues, own earlier forms |
| Seniors with a login of the site | Login of the site | Also the results of the people below them |

- **Access** is a right of its own (`appraisal.models.Access`). Being a super user gives nothing: no menu entry, no results,
  no set-up. Somebody with full access gives or takes it in admin under Appraisal access; nobody else sees that page. The
  last one with full access cannot be taken away. A super user without access cannot change the login, password or email
  of somebody who has it. Whoever corrects questions or translations needs full access too.
- While an evaluation runs, a senior never sees marks given above them, also when the path leaves them out.
- Nobody of the office changes their own form, its path, who gives feedback about them, or their own place in the
  hierarchy, and they put nobody on their own level or under themselves or their boss. They also cannot change the email,
  mobile, login, password, link, level or boss, or switch off anybody who marks them or could be
  asked about them: everybody above, their checking path, their direct reports, the same boss, the same level
  (`access.could_write_on`). The page says the same whether or not somebody was asked. An office of one person needs a
  superuser without an entry on the staff list for this. Tie every login of the office and of management to its person
  on the staff list: that is how the site knows which form is their own.
- Whoever sets passwords could enter as somebody else. Each visit with a link is noted in that person's history.

`appraisal/access.py` is the only place that decides this. Every page is guarded there and `tests/test_access.py` walks
all addresses, so a new page without a guard fails the tests. Nothing is registered in Django admin.

## The pages

All of the office's pages stand under one row of tabs. The tab **How to use** explains everything in the site itself: who
does what, an evaluation step by step, what staff do, what is on which page, what to do when something goes wrong, who sees
what, and who can open the pages. Staff find a short version on their own first page, in their language.

- **People**: one line per person, with a search box and a choice to see only entries where something is missing. A
  person's page has the whole staff list beside it, so the next person is one press away.
- **Questions**: English and Marathi side by side. A question's page has the three languages in three columns, all
  questions beside it, and Save and open the next one.
- **Evaluations**: every evaluation shows its five steps (prepare and start, mail the links, people answer, close, show the results)
  and one line that says what the office does now (`office_rounds.way_of`). Before the start the page of the evaluation holds the
  open points and the table of who evaluates whom; after it, where each person stands together with their mail and link.

Everything is small with a mouse and large enough for a finger on a phone or tablet (`office.css`, `staff.css`).

## An evaluation, step by step

1. **People**: name, level, team, groups, who they report to, personal email and personal mobile. One by one or from Excel.
2. **Levels and teams**: the order of the levels, and a checking path for a level, team or group if the usual way up does not fit.
3. **Questions**: parts, and who gets each part (everybody, a level, a level and above, a team, a group, a person). One by one
   or from Excel. A question can depend on earlier answers ("show only if").
4. **Evaluations > New evaluation**: days, the period in which papers are counted, whether every answer locks at once, and 360 feedback.
5. Look at the list (who gets what, who checks, who is asked for feedback), then **Start**. Questions and checking paths are copied to each form.
6. **Mail the links**. The first mail carries the link and a password; later ones only the link. The WhatsApp button opens
   WhatsApp with the message and link written; the password is never in it.
7. Follow the evaluation on its page, send reminders, **Close**, then **Show results to staff** if wanted.

## The checking path

A path is a list of steps; the last one is final. A step is "so many levels above", "the nearest senior of a level" or a
named person. The nearest path counts: the person's own, then a group's (by name), the team's, the level's, else the
evaluation's usual way up. Any number of steps from one to eight; levels can be left out and a senior in the middle can be final.

A change in the set-up never touches a running form. The evaluation page lists the forms whose path would differ today and
applies it on request (not for a form whose path was changed by hand): steps already sent stay first, a senior who stays keeps unsent marks, unsent marks of a senior taken
off are removed (counted in the history), and without any step left the last one sent becomes final.

## Marks

Only seniors' marks count; the person's own answers stand beside them. For each question the highest senior who marked it
decides; one overall mark by the highest senior replaces the question marks. Mark % = marks given / most marks possible,
over the questions that show, count and were marked. Blank, hidden and "does not apply" questions are left out, never 0.
"Common %" uses only the parts that everybody gets, to compare people with different questions.

## 360 feedback

| Side | Who | Shown as |
| --- | --- | --- |
| Above | The seniors of the checking path | The final mark, as before, with their names for management |
| Below | Everybody who reports to the person | Average of the group |
| Same level | The same boss first, then the same team, then anybody of the level; spread evenly (default 5 about each person) | Average of the group |
| Own | The person | Beside the others, never counted |

**Who is asked** is set when the evaluation starts (`services/feedback.py`). The office can ask more people or take somebody off
who has not sent yet. If the evaluation allows it, everybody can also pick up to five people themselves, above, below or beside, but
nobody of the office, because the office hands out the passwords.
A senior outside the checking path who gives feedback counts with the same level. Anybody can say "I do not know this
person well enough".

**Questions**: "Who answers" decides. "The person, the seniors and colleagues" asks all with the same words, so write such a
question so that it reads well about somebody else. "Only colleagues" is on no form. A question for colleagues can depend
only on a question they answer too. On the Questions page many questions can be switched at once.

**Nobody is told who wrote what.** The office sees who was asked and who has sent, never for their own form. Results are
worked out once, at the first close of the evaluation, and only these are kept for the pages (`Form.feedback_result`), without a
name. Feedback then ends for good: opening the evaluation again changes only own answers and seniors' marks, because one giver
more or less between two results would tell what that person said. Sent feedback is opened by nobody, also not by the one
who wrote it. A reminder shows no day on the office's page. A
group needs at least three people (the evaluation can ask for more). Is one group smaller, all colleagues are put together; are
they too few together, nothing shows; the same goes for the texts of one question. Texts are shown word for word, in the order of the alphabet. Management reads them
after the close, seniors and the person once results are shown. The names are in the database, as they must be.

**360 mark** = the seniors' final mark and the groups, each by its weight in the evaluation (default 50, 25 and 25;
fixed from the start of the evaluation). A side
without a result is left out and the others share its weight. Without a final mark or without a group there is no 360 mark.
"I cannot say" is left out, never 0. The final mark itself does not change through feedback.

**Papers sent back**: challans and agreements filled under the person's AVNI name (set on the person's page) in the evaluation's
period, and how many the data team rejected at least once. Counted from the first day checking was on for a city. Shown
beside the marks and never part of them. The figures are kept with a form when it is finished.

## Everybody together: one report per person

An evaluation can work in a second way, chosen at the top of its settings and fixed at the start. Nobody checks step by step. The
office names a supervisor and any number of colleagues for each person (up to 12 evaluators). They all evaluate at the same
time, count alike, and the person answers the same questions about themselves.

- **Who evaluates whom**: a table with Name, Self, Supervisor and as many colleagues as needed, on the page of the evaluation: Change
  in a row, Add a person, or the whole table with Excel. Only people in the table get a form; evaluators need none. An upload changes only the people in the file and
  asks about names it does not know. After the start, evaluators are changed on the person's form.
- **What evaluators see**: their people to evaluate, and nothing about who else evaluates or in what role. Each question with
  answers to pick from has an optional comment. Strengths and improvements are ordinary text questions.
- **Result**: Self and Others, each out of 100, and the difference. Others is the average of everybody who evaluated.
  Under the least number of evaluations (3; the office may set 2) nothing of the others shows. With 2, each of them can work
  out the other's marks, and the page says so.
- **Report (PDF)**: both figures, every question with how many people chose each answer, the comments and the written
  answers. Every block has a frame; short questions stand two beside each other, long comments get the whole width
  (`person_report.in_lines`).
  Questions stand in English and Marathi, and in Hindi where there is some; what people wrote stays as they wrote it. Nobody
  who evaluated is named and no role is mentioned. Office and management download it under Results once the evaluation is closed,
  one by one or all together, never their own there. The person gets it under My result once results are shown, also with the
  mailed link. Seniors do not see it: the supervisor is one of the evaluators.
- **Nothing is kept**: the PDF is made fresh each time by the PDF service under a random id and written over with an empty
  page straight after. The id is noted (`PdfToEmpty`) until that is done, so a later download cleans up after a broken one.
- **The office itself**: who evaluates a member of the office is neither shown to them nor set by them, and while such a
  evaluation runs they change no email, login or password of others. Whoever is evaluated can prepare the evaluation, but somebody
  else of the office has to start, follow, mail and close it. So the office needs at least one person who is not evaluated.
- **Logins**: every login with office or management rights should be set on that person's staff entry. Without it the site
  cannot tell which form is theirs. The page before the start lists logins without an entry.
- **Passwords at the start**: a password of an evaluator that was set by somebody evaluated in the evaluation ends. The first
  mail brings a new one. Until an evaluation is sent, the evaluator's link and password open it, and the page says so.
- **What counts**: only questions that both the person and the evaluators answer count in the two percentages.

Logic: `services/evaluators.py`, `services/feedback.py` (`named`, `picked`, `result_of`), `services/person_report.py`,
`services/pdf.py`. Look of the report: `templates/appraisal/report/`.

## Languages

Questions, explanations, topics, parts and answers have English, Marathi and Hindi. Marathi is needed before an everybody
together evaluation can start. Hindi is optional and is offered on a form once every question of it has a Hindi text. Page words
are in `words.py`; a missing text falls back to English. Changing the language never changes an answer.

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
2. In the deploy menu: `appraisal-setup` (4 levels, 2 teams and the 25 questions in English and Marathi; no people and no
   logins), `notification-config` (the mail job) and `menu-seed` (the menu entry). All are safe to run again:
   `seed_appraisal_setup` fills only a list that is empty. Names and questions can be changed on the pages afterwards. The
   8 questions for leaders go to the group "Leads a team"; put people into it on their page.
3. Once, on the server: `python manage.py appraisal_access <login> <login>` with the first logins that get full access. It
   refuses while somebody active has it. From then on access is given in admin.
4. `BASE_APP_URL` must be the public address of the site, because the links in the mails use it.
5. The reports need the PDF service: `PDF_SERVICE_URL`, `PDF_FETCH_URL` and `PDF_SECRET_KEY`.

To try it on an empty test database with `DEBUG` on: `python manage.py seed_appraisal --example` (made-up people only).

## Adding later

An official WhatsApp service: replace `mail.whatsapp` by a sender and
call it from `mail.run`.

Tests: `python manage.py test appraisal --settings=shelter.test_settings`.
