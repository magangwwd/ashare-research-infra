"""Offline tests: Drive HTTP failures reveal only fixed operation labels."""
import unittest
from unittest.mock import Mock, patch

from data_pipeline.drive_publish import API, UPLOAD, Drive, PublishError, safe_request_operation
from requests import ConnectionError


class SafeDriveDiagnosticTests(unittest.TestCase):
    def test_410_upload_session_never_leaks_url_or_token(self):
        session = Mock()
        session.request.return_value.status_code = 410
        secret_url = "https://www.googleapis.com/upload/drive/v3/files?upload_id=PRIVATE_SESSION_TOKEN"
        with self.assertRaises(PublishError) as caught:
            Drive(session).request(
                "PUT", secret_url, expected=(200, 201, 308), data=b"test",
                headers={"Content-Range": "bytes 0-3/4"},
            )
        message = str(caught.exception)
        self.assertIn("Drive request failed (410)", message)
        self.assertIn("operation=resumable_upload", message)
        self.assertNotIn("PRIVATE_SESSION_TOKEN", message)
        self.assertNotIn("upload_id=", message)
        self.assertEqual(session.request.call_count, 1)

    def test_410_media_read_classified_separately(self):
        session = Mock()
        session.request.return_value.status_code = 410
        with self.assertRaises(PublishError) as caught:
            Drive(session).request(
                "GET", "https://www.googleapis.com/drive/v3/files/private-file-id",
                params={"alt": "media", "supportsAllDrives": "true"},
            )
        self.assertIn("operation=read_file_media", str(caught.exception))
        self.assertNotIn("private-file-id", str(caught.exception))

    def test_410_listing_classified(self):
        self.assertEqual(safe_request_operation("GET",
                         "https://www.googleapis.com/drive/v3/files", {"params": {"q": "private"}}),
                         "list_files")

    def test_410_upload_start_classified(self):
        self.assertEqual(safe_request_operation("POST",
                         "https://www.googleapis.com/upload/drive/v3/files"),
                         "start_resumable_upload")

    def test_other_url_is_not_echoed(self):
        session = Mock()
        session.request.return_value.status_code = 403
        with self.assertRaises(PublishError) as caught:
            Drive(session).request("POST", "https://www.googleapis.com/other/private?secret=123")
        self.assertIn("operation=other_drive_request", str(caught.exception))
        self.assertNotIn("secret=123", str(caught.exception))


class DrivePublicationFaultTests(unittest.TestCase):
    @staticmethod
    def response(status, body=None, headers=None):
        return Mock(status_code=status, headers=headers or {}, json=Mock(return_value=body or {}))

    def start(self, drive, body=None):
        return drive.request(
            "POST", UPLOAD, params={"uploadType": "resumable"},
            json={"id": "same-preallocated-id"} if body is None else body,
        )

    @patch("data_pipeline.drive_publish.time.sleep")
    def test_transient_503_retries_only_session_start_with_same_id(self, sleep):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        session = Mock()
        session.request.side_effect = [
            self.response(200, {"ids": ["example-id"]}),
            self.response(503),
            self.response(200, headers={"Location": UPLOAD + "?upload_id=fixture"}),
            self.response(201),
        ]
        with TemporaryDirectory() as directory:
            path = Path(directory) / "sample.parquet"
            path.write_bytes(b"fixtures")
            self.assertEqual(Drive(session).upload("stage", "sample", path), "example-id")
        calls = session.request.call_args_list
        self.assertEqual([c.args[0] for c in calls], ["GET", "POST", "POST", "PUT"])
        self.assertEqual(calls[1], calls[2])
        self.assertEqual(calls[1].kwargs["json"]["id"], "example-id")
        sleep.assert_called_once_with(1)

    @patch("data_pipeline.drive_publish.time.sleep")
    def test_session_start_503_exhausts_bounded_retries(self, sleep):
        session = Mock()
        session.request.return_value = self.response(503)
        with self.assertRaisesRegex(PublishError, r"\(503\); operation=start_resumable_upload"):
            self.start(Drive(session))
        self.assertEqual(session.request.call_count, 3)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [1, 2])

    @patch("data_pipeline.drive_publish.time.sleep")
    def test_session_without_id_conflict_and_lost_response_fail_closed(self, sleep):
        for body, outcome in (({}, self.response(503)), (None, self.response(409)),
                              (None, ConnectionError("PRIVATE_SESSION_TOKEN"))):
            with self.subTest(body=body, outcome=outcome):
                session = Mock()
                session.request.side_effect = [outcome]
                with self.assertRaises(PublishError) as cm:
                    self.start(Drive(session), body)
                self.assertNotIn("PRIVATE_SESSION_TOKEN", str(cm.exception))
                self.assertEqual(session.request.call_count, 1)
        sleep.assert_not_called()

    @patch("data_pipeline.drive_publish.time.sleep")
    def test_folder_lookup_404_does_not_mask_create_503(self, sleep):
        session = Mock()
        session.request.side_effect = [
            self.response(200, {"ids": ["example-id"]}), self.response(503),
            self.response(404),
        ]
        with self.assertRaisesRegex(PublishError, r"Folder creation.*\(503\)") as cm:
            Drive(session).create_folder("parent", "fixture")
        self.assertNotIn("example-id", str(cm.exception))
        calls = session.request.call_args_list
        self.assertEqual([(c.args[0], c.args[1]) for c in calls],
                         [("GET", API + "/generateIds"), ("POST", API),
                          ("GET", API + "/example-id")])
        sleep.assert_not_called()


if __name__ == "__main__":
    unittest.main()
