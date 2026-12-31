"""Fail-closed regression tests for remote media receipts."""
import hashlib
import unittest

from data_pipeline.drive_batch_plan import (
    BatchPlanError, build_verified_receipt_ledger, plan_batches,
)
from data_pipeline.drive_remote_receipts import (
    verified_resume_plan, verify_remote_media_receipts,
)


class RemoteReceiptTests(unittest.TestCase):
    def setUp(self):
        self.payload = b"verified-content"
        self.items = [{"path": "a.parquet", "bytes": len(self.payload),
                       "sha256": hashlib.sha256(self.payload).hexdigest()}]
        self.candidates = [{"path": "a.parquet", "file_id": "file-1"}]
        self.meta = {"id": "file-1", "name": "a.parquet", "parents": ["stage-1"],
                     "trashed": False, "appProperties": {"source_run_id": "run-1"}}

    def check(self, metadata=None, media=None, candidates=None):
        return verify_remote_media_receipts(
            self.items, self.candidates if candidates is None else candidates,
            stage_id="stage-1", source_run_id="run-1",
            read_metadata=lambda _: self.meta if metadata is None else metadata,
            read_media=lambda _: self.payload if media is None else media)

    def test_valid_actual_media(self):
        receipt = self.check()[0]
        self.assertEqual(receipt["sha256"], self.items[0]["sha256"])

    def test_wrong_parent(self):
        with self.assertRaises(BatchPlanError):
            self.check(metadata={**self.meta, "parents": ["other"]})

    def test_wrong_source(self):
        with self.assertRaises(BatchPlanError):
            self.check(metadata={**self.meta, "appProperties": {"source_run_id": "other"}})

    def test_corrupted_media(self):
        with self.assertRaises(BatchPlanError):
            self.check(media=b"tampered")

    def test_wrong_file_id(self):
        with self.assertRaises(BatchPlanError):
            self.check(metadata={**self.meta, "id": "different"})

    def test_duplicate_id(self):
        with self.assertRaises(BatchPlanError):
            self.check(candidates=self.candidates * 2)

    def test_reader_failure(self):
        with self.assertRaises(BatchPlanError):
            verify_remote_media_receipts(
                self.items, self.candidates, stage_id="stage-1", source_run_id="run-1",
                read_metadata=lambda _: (_ for _ in ()).throw(RuntimeError("private detail")),
                read_media=lambda _: self.payload)


class VerifiedResumePlanTests(unittest.TestCase):
    setUp = RemoteReceiptTests.setUp
    check = RemoteReceiptTests.check

    def resume(self, *, recorded=(), candidates=None, second_pointer=None,
               media=None, expires=200):
        pointer = b"fixture pointer"
        pointer_sha = hashlib.sha256(pointer).hexdigest()
        pointer_values = iter([pointer, pointer if second_pointer is None else second_pointer])
        items = self.items + [{"path": "b.parquet", "bytes": 1,
                              "sha256": hashlib.sha256(b"b").hexdigest()}]
        ledger = build_verified_receipt_ledger(
            items, list(recorded), stage_id="stage-1", source_run_id="run-1",
            pointer_sha256=pointer_sha)
        checkpoint = {"schema_version": 1, "stage_id": "stage-1",
                      "source_run_id": "run-1", "expires_at_epoch": expires,
                      "inventory_sha256": plan_batches(items)["inventory_sha256"],
                      "production_switch_allowed": False}
        return verified_resume_plan(
            items, ledger, self.candidates if candidates is None else candidates,
            stage_id="stage-1", source_run_id="run-1",
            pointer_sha256=pointer_sha, checkpoint=checkpoint, now_epoch=100,
            read_pointer=lambda: next(pointer_values), read_metadata=lambda _: self.meta,
            read_media=lambda _: self.payload if media is None else media)

    def test_interrupt_before_receipt_can_adopt_sha_verified_object(self):
        result = self.resume()
        self.assertEqual(result["verified_file_count"], 1)
        self.assertEqual(result["missing_file_count"], 1)
        self.assertEqual(result["batches"][0]["paths"], ["b.parquet"])
        self.assertIs(result["production_switch_allowed"], False)

    def test_cached_receipt_cannot_hide_remote_corruption(self):
        with self.assertRaisesRegex(BatchPlanError, "remote media SHA"):
            self.resume(recorded=self.check(), media=b"tampered")

    def test_recorded_file_not_listed_blocks_instead_of_reuploading(self):
        with self.assertRaisesRegex(BatchPlanError, "missing or replaced"):
            self.resume(recorded=self.check(), candidates=[])

    def test_pointer_change_during_readback_blocks_resume_plan(self):
        with self.assertRaisesRegex(BatchPlanError, "pointer changed"):
            self.resume(second_pointer=b"replaced")

    def test_expired_checkpoint_blocks_resume_plan(self):
        with self.assertRaisesRegex(BatchPlanError, "expired"):
            self.resume(expires=100)


if __name__ == "__main__":
    unittest.main()
