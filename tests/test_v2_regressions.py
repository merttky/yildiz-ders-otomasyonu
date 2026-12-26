"""Situations v2.0.0 joined and later versions missed. Only external I/O is mocked."""
import datetime
import unittest
from unittest.mock import Mock, patch

from ytu_client import YTUSessionManager

NINE = datetime.datetime(2026, 10, 12, 9)


def card(number, name):
    return f'<div class="card"><a onclick="ViewLessonProgramAsStudent.start({number})">{name}</a></div>'


def button(detail, number, start, end="11:50:00"):
    # Same date format as the live LMS.
    return (f"<a onclick=\"attendLessonProgram({detail}, {number}, '12.10.2026 {start}', "
            f"'12.10.2026 {end}')\">Derse Katıl</a>")


class V2RegressionTests(unittest.TestCase):
    def setUp(self):
        self.manager = YTUSessionManager("demo", "test")
        self.client = self.manager.client
        self.client.logged_in = True
        self.client._validate_session = Mock(return_value=True)
        self.client.session.get = Mock(return_value=Mock(status_code=200, text="cockpit", headers={}))
        self.client.session.post = Mock(side_effect=self.reply)
        self.cards = [card(1, "Matematik 1"), card(2, "Fizik 1")]
        self.buttons = {"1": button(7, 1, "09:00:00")}

    def reply(self, url, data, **kwargs):
        if url.endswith("GetCourseTab"):
            body = {"IsSuccess": True, "Html": "".join(self.cards)}
        elif url.endswith("ListLessonProgramAttendance"):
            body = {"IsSuccess": True, "Html": self.buttons.get(data["LessonProgramNo"], "<table></table>")}
        else:
            body = {"IsSuccess": True, "ScriptBag": {"JoinUrl": "meeting-" + data["LessonProgramDetailNo"]}}
        response = Mock(status_code=200, headers={"Content-Type": "application/json"})
        response.json.return_value = body
        return response

    def link(self, name="Matematik 1", number="1", now=NINE):
        with patch("ytu_client.datetime.datetime", wraps=datetime.datetime) as clock:
            clock.now.return_value = now
            return self.manager.get_zoom_link_safe(name, number, NINE)

    def test_meeting_moved_later_is_joined_when_it_becomes_active(self):
        self.buttons["1"] = button(7, 1, "09:30:00")
        self.assertIsNone(self.link(now=NINE.replace(minute=10)))
        self.assertEqual(self.link(now=NINE.replace(minute=15)), "meeting-7")

    def test_changed_program_number_falls_back_to_name(self):
        self.assertEqual(self.link(number="99"), "meeting-7")

    def test_partial_name_without_program_number(self):
        self.assertEqual(self.link("matematik", None), "meeting-7")

    def test_same_name_cards_use_the_one_with_a_meeting(self):
        self.cards.insert(0, card(3, "Matematik 1"))
        self.assertEqual(self.link(number=None), "meeting-7")

    def test_two_buttons_for_the_same_hour_use_the_first(self):
        self.buttons["1"] += button(8, 1, "09:00:00")
        self.assertEqual(self.link(), "meeting-7")

    def test_saved_number_wins_over_name(self):
        self.buttons["2"] = button(9, 2, "09:00:00")
        self.assertEqual(self.link("Matematik 1", "2"), "meeting-9")


if __name__ == "__main__":
    unittest.main()
