"""Hindi as a third language of the questions: optional, kept by the page and by both Excel files."""

import io

import openpyxl
from django.core.exceptions import ValidationError

from appraisal import constants as c
from appraisal.models import Person, Question
from appraisal.services import people_excel, question_excel, questions
from appraisal.tests.support import Case


class HindiTest(Case):
    def test_options_go_through_excel_and_back(self):
        question = Question.objects.get(code="1")
        for options in ([{"code": "1", "en": "Rarely", "mr": "क्वचितच", "hi": "कभी-कभार", "points": 1}, {"code": "2", "en": "Always", "mr": "", "hi": "हमेशा", "points": 4}],
                        [{"code": "1", "en": "Rarely", "mr": "क्वचितच", "points": 1}, {"code": "2", "en": "Always", "mr": "", "points": 4}]):
            question.options = options
            self.assertEqual(question_excel.options_of(c.SCALE, question_excel.options_text(question)), options)

    def test_an_answer_cannot_hold_the_sign_between_languages(self):
        for words in (("a / b", "", ""), ("a", "b / c", ""), ("a", "b", "c / d")):
            with self.assertRaises(ValidationError):
                questions.option_of("1", words[0], words[1], 1, words[2])

    def test_the_excel_file_has_hindi_columns_and_the_form_keeps_the_words(self):
        Question.objects.filter(code="1").update(title_hi="दिन की योजना बनाना")
        self.sign_in("office", c.FULL)
        sheet = openpyxl.load_workbook(io.BytesIO(self.get("questions_template").content))["Questions"]
        place = [cell.value for cell in sheet[1]].index("Question (Hindi)")
        self.assertIn("दिन की योजना बनाना", [row[place].value for row in sheet.iter_rows(min_row=2)])
        self.start()
        found = {one["code"]: one for one in self.form("esha").questions}
        self.assertEqual((found["1"]["title_hi"], found["2"]["title_hi"]), ("दिन की योजना बनाना", ""))

    def test_hindi_as_the_language_of_a_person_survives_the_staff_excel(self):
        person = self.people["esha"]
        person.language = c.HINDI
        person.save()
        self.assertEqual(people_excel.LANGUAGE_WORDS["hindi"], c.HINDI)
        self.assertEqual(people_excel.in_words(Person.objects.get(pk=person.pk))["language"], "Hindi")
