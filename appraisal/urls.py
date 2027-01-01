from django.conf.urls import url

from appraisal import office_people, office_questions, office_rounds, result_views, staff_views

app_name = "appraisal"
KEY = r"(?P<key>[A-Za-z0-9_-]{8,24})"
PK = r"(?P<pk>\d+)"

urlpatterns = [
    # staff: also open with a mailed link
    url(r"^$", staff_views.home, name="home"),
    url(r"^open/$", staff_views.open_link, name="open"),
    url(r"^password/$", staff_views.password, name="password"),
    url(r"^leave/$", staff_views.leave, name="leave"),
    url(r"^language/$", staff_views.choose_language, name="language"),
    url(r"^form/" + KEY + r"/$", staff_views.form, name="form"),
    url(r"^form/" + KEY + r"/answer\.json$", staff_views.save, name="save"),
    url(r"^form/" + KEY + r"/end\.json$", staff_views.save_end, name="save_end"),
    url(r"^form/" + KEY + r"/keep\.json$", staff_views.keep, name="keep"),
    url(r"^form/" + KEY + r"/send\.json$", staff_views.send, name="send"),
    url(r"^my-result/" + KEY + r"/$", staff_views.my_result, name="my_result"),
    # results: signed in to the site
    url(r"^results/$", result_views.results, name="results"),
    url(r"^results/all\.xlsx$", result_views.export, name="results_export"),
    url(r"^results/" + KEY + r"/$", result_views.result, name="result"),
    url(r"^results/" + KEY + r"/form\.xlsx$", result_views.export_one, name="result_export"),
    # set-up: the appraisal office
    url(r"^office/people/$", office_people.people, name="people"),
    url(r"^office/people/add/$", office_people.person, name="person_add"),
    url(r"^office/people/" + PK + r"/$", office_people.person, name="person"),
    url(r"^office/people/" + PK + r"/act/$", office_people.person_act, name="person_act"),
    url(r"^office/people/" + PK + r"/whatsapp/(?P<round_pk>\d+)/$", office_people.whatsapp, name="whatsapp"),
    url(r"^office/people/excel/$", office_people.people_excel, name="people_excel"),
    url(r"^office/people/template\.xlsx$", office_people.people_template, name="people_template"),
    url(r"^office/lists/$", office_people.lists, name="lists"),
    url(r"^office/questions/$", office_questions.parts, name="parts"),
    url(r"^office/questions/part/add/$", office_questions.part, name="part_add"),
    url(r"^office/questions/part/" + PK + r"/$", office_questions.part, name="part"),
    url(r"^office/questions/part/(?P<part_pk>\d+)/question/$", office_questions.question, name="question_add"),
    url(r"^office/questions/" + PK + r"/$", office_questions.question, name="question"),
    url(r"^office/questions/excel/$", office_questions.questions_excel, name="questions_excel"),
    url(r"^office/questions/template\.xlsx$", office_questions.questions_template, name="questions_template"),
    url(r"^office/rounds/$", office_rounds.rounds, name="rounds"),
    url(r"^office/rounds/add/$", office_rounds.round_edit, name="round_add"),
    url(r"^office/rounds/" + PK + r"/$", office_rounds.round_page, name="round"),
    url(r"^office/rounds/" + PK + r"/edit/$", office_rounds.round_edit, name="round_edit"),
    url(r"^office/rounds/" + PK + r"/act/$", office_rounds.round_act, name="round_act"),
    url(r"^office/form/" + KEY + r"/$", office_rounds.form_page, name="office_form"),
    url(r"^office/form/" + KEY + r"/act/$", office_rounds.form_act, name="form_act"),
]
