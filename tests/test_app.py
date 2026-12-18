import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from app import create_app


class SupportFormTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database = str(Path(self.temp_dir.name) / "test.sqlite")
        self.app = create_app(
            {
                "TESTING": True,
                "SECRET_KEY": "test-key",
                "DATABASE": self.database,
            }
        )
        self.client = self.app.test_client()

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_support_request_is_saved_and_confirmation_is_shown(self):
        response = self.client.post(
            "/support",
            data={
                "name": "  Alex Morgan  ",
                "email": " alex@example.com ",
                "reference": "YR-123",
                "message": "  My delivery arrived late.  ",
            },
            follow_redirects=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Your support request is in", response.data)
        with closing(sqlite3.connect(self.database)) as connection:
            ticket = connection.execute(
                "SELECT name, email, reference, message FROM support_tickets"
            ).fetchone()
        self.assertEqual(
            ticket, ("Alex Morgan", "alex@example.com", "YR-123", "My delivery arrived late.")
        )

    def test_invalid_email_is_rejected_without_saving(self):
        response = self.client.post(
            "/support",
            data={
                "name": "Alex",
                "email": "not-an-email",
                "reference": "",
                "message": "Please call me.",
            },
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn(b"Please enter a valid email address.", response.data)
        with closing(sqlite3.connect(self.database)) as connection:
            count = connection.execute("SELECT COUNT(*) FROM support_tickets").fetchone()[0]
        self.assertEqual(count, 0)


class StudentManagementTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database = str(Path(self.temp_dir.name) / "school.sqlite")
        self.app = create_app(
            {
                "TESTING": True,
                "SECRET_KEY": "test-key",
                "DATABASE": self.database,
            }
        )
        self.client = self.app.test_client()

    def tearDown(self):
        self.temp_dir.cleanup()

    def add_student(self):
        return self.client.post(
            "/students",
            data={
                "name": "Maya Johnson",
                "student_number": "STU-1042",
                "class_name": "Year 10",
                "email": "maya@example.edu",
                "tuition_fee": "1200",
            },
            follow_redirects=True,
        )

    def test_dashboard_and_student_record_render(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Your school at a glance", response.data)

        response = self.add_student()
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Maya Johnson", response.data)
        self.assertIn(b"STU-1042", response.data)

    def test_grade_timetable_and_fee_records_are_saved(self):
        self.add_student()
        with closing(sqlite3.connect(self.database)) as connection:
            student_id = connection.execute(
                "SELECT id FROM students WHERE student_number = 'STU-1042'"
            ).fetchone()[0]

        grade_response = self.client.post(
            "/grades",
            data={
                "student_id": str(student_id),
                "subject": "Mathematics",
                "assessment": "Midterm",
                "score": "85",
                "max_score": "100",
            },
            follow_redirects=True,
        )
        self.assertIn(b"85.0%", grade_response.data)
        self.assertIn(b" B", grade_response.data)

        timetable_response = self.client.post(
            "/timetable",
            data={
                "student_id": str(student_id),
                "subject": "Mathematics",
                "day": "Monday",
                "start_time": "09:00",
                "end_time": "10:00",
                "room": "Room 2",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Room 2", timetable_response.data)

        fees_response = self.client.post(
            "/fees",
            data={
                "student_id": str(student_id),
                "amount": "300",
                "paid_on": "2026-12-16",
                "note": "First installment",
            },
            follow_redirects=True,
        )
        self.assertIn(b"$900.00", fees_response.data)
        self.assertIn(b"First installment", fees_response.data)

    def test_invalid_grade_and_overlapping_class_are_rejected(self):
        self.add_student()
        with closing(sqlite3.connect(self.database)) as connection:
            student_id = connection.execute(
                "SELECT id FROM students WHERE student_number = 'STU-1042'"
            ).fetchone()[0]

        invalid_grade = self.client.post(
            "/grades",
            data={
                "student_id": str(student_id),
                "subject": "Science",
                "assessment": "Quiz",
                "score": "101",
                "max_score": "100",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Score cannot be greater than the maximum score.", invalid_grade.data)

        schedule = {
            "student_id": str(student_id),
            "subject": "Science",
            "day": "Tuesday",
            "start_time": "10:00",
            "end_time": "11:00",
            "room": "Lab",
        }
        self.client.post("/timetable", data=schedule)
        schedule["start_time"] = "10:30"
        schedule["end_time"] = "11:30"
        overlap = self.client.post("/timetable", data=schedule, follow_redirects=True)
        self.assertIn(b"This class overlaps another class", overlap.data)
        with closing(sqlite3.connect(self.database)) as connection:
            count = connection.execute("SELECT COUNT(*) FROM timetable").fetchone()[0]
            grade_count = connection.execute("SELECT COUNT(*) FROM grades").fetchone()[0]
        self.assertEqual(count, 1)
        self.assertEqual(grade_count, 0)


if __name__ == "__main__":
    unittest.main()
