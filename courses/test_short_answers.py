from django.test import SimpleTestCase

from .short_answers import matches_short_answer


class ShortAnswerMatchingTests(SimpleTestCase):
    def test_sentence_period_does_not_change_a_short_answer(self):
        prompt = "How many rows are needed for three inputs?"
        accepted = "8\neight"
        for answer in ("8.", " EIGHT. ", "８．"):
            with self.subTest(answer=answer):
                self.assertTrue(matches_short_answer(answer, accepted, prompt))
        for answer in ("8.5", "8 or 9", "8 bytes", "X = 8"):
            with self.subTest(answer=answer):
                self.assertFalse(matches_short_answer(answer, accepted, prompt))

    def test_assignment_must_name_the_requested_variable_and_match_the_key(self):
        prompt = "For X = (A AND B) OR C, give X when A=0, B=1, C=0."
        accepted = "0\nzero"
        for answer in ("X = 0", "x=0."):
            with self.subTest(answer=answer):
                self.assertTrue(matches_short_answer(answer, accepted, prompt))
        for answer in ("X = 1", "A = 0", "X != 0", "X = 0 or 1", "X = 0 V"):
            with self.subTest(answer=answer):
                self.assertFalse(matches_short_answer(answer, accepted, prompt))
