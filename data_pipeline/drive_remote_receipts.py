"""Read-only Drive media receipt verification. Never grants upload or publish permission."""
from __future__ import annotations

import hashlib

from .drive_batch_plan import (
    BatchPlanError, plan_batches, plan_resume_from_ledger,
    validate_persisted_receipt_ledger, validate_resume_checkpoint,
)


def verify_remote_media_receipts(items, candidates, *, stage_id, source_run_id,
                                 read_metadata, read_media):
    """Re-read each candidate's exact Drive object and hash its actual bytes.

    Callbacks must be authenticated Drive readers. No cached/local receipt is
    accepted as evidence. Any mismatch aborts the entire reconciliation.
    """
    plan_batches(items)
    if not isinstance(stage_id, str) or not stage_id or not isinstance(source_run_id, str) or not source_run_id:
        raise BatchPlanError("missing stage/source identity")
    if not callable(read_metadata) or not callable(read_media) or not isinstance(candidates, list):
        raise BatchPlanError("invalid remote reader or candidates")
    expected = {item["path"]: item for item in items}
    paths, ids, receipts = set(), set(), []
    for candidate in candidates:
        if not isinstance(candidate, dict):
            raise BatchPlanError("invalid remote candidate")
        path, file_id = candidate.get("path"), candidate.get("file_id")
        if (not isinstance(path, str) or path not in expected or path in paths
                or not isinstance(file_id, str) or not file_id or file_id in ids):
            raise BatchPlanError("duplicate or unknown remote object")
        paths.add(path)
        ids.add(file_id)
        try:
            meta = read_metadata(file_id)
            data = read_media(file_id)
        except Exception as exc:
            raise BatchPlanError("remote media verification unavailable") from None
        if not isinstance(meta, dict) or meta.get("id") != file_id or meta.get("trashed") is not False:
            raise BatchPlanError("remote object identity mismatch")
        if meta.get("parents") != [stage_id] or meta.get("name") != path:
            raise BatchPlanError("remote stage or path mismatch")
        # Source identity must be bound to the remote object, not to a local receipt.
        props = meta.get("appProperties")
        if not isinstance(props, dict) or props.get("source_run_id") != source_run_id:
            raise BatchPlanError("remote source identity mismatch")
        if not isinstance(data, bytes):
            raise BatchPlanError("remote media bytes unavailable")
        item = expected[path]
        digest = hashlib.sha256(data).hexdigest()
        if len(data) != item["bytes"] or digest != item["sha256"]:
            raise BatchPlanError("remote media SHA or size mismatch")
        receipts.append({"path": path, "file_id": file_id, "stage_id": stage_id,
                         "source_run_id": source_run_id, "bytes": len(data), "sha256": digest})
    return receipts


def verified_resume_plan(items, ledger, candidates, *, stage_id, source_run_id,
                         pointer_sha256, checkpoint, now_epoch,
                         read_pointer, read_metadata, read_media, batch_size=500):
    """Construct a missing-only audit plan from fresh bytes, never a write grant.

    Candidates must come from a complete fresh listing of the isolated stage.
    A file uploaded before a ledger was persisted can be adopted only after
    media verification; a ledger-listed file vanishing or changing ID aborts.
    This does not acquire a lease, guarantee listing completeness, or fence a writer.
    """
    fingerprint = plan_batches(items, batch_size=batch_size)["inventory_sha256"]
    validate_resume_checkpoint(checkpoint, inventory_sha256=fingerprint,
                               stage_id=stage_id, source_run_id=source_run_id,
                               now_epoch=now_epoch)
    validate_persisted_receipt_ledger(ledger, inventory_sha256=fingerprint,
                                      stage_id=stage_id, source_run_id=source_run_id,
                                      pointer_sha256=pointer_sha256)

    def require_same_pointer():
        try:
            content = read_pointer()
        except Exception:
            raise BatchPlanError("pointer read unavailable; audit blocked") from None
        if not isinstance(content, bytes) or hashlib.sha256(content).hexdigest() != pointer_sha256:
            raise BatchPlanError("pointer changed; audit blocked")

    require_same_pointer()
    # The lower-level planner accepts entries as parameters. This public audit
    # path creates those entries only from actual media readback, not receipts.
    fresh = verify_remote_media_receipts(
        items, candidates, stage_id=stage_id, source_run_id=source_run_id,
        read_metadata=read_metadata, read_media=read_media)
    current = {r["path"]: r["file_id"] for r in fresh}
    if any(current.get(r["path"]) != r["file_id"] for r in ledger["receipts"]):
        raise BatchPlanError("previously recorded object missing or replaced; audit blocked")
    output = plan_resume_from_ledger(
        items, ledger, fresh, stage_id=stage_id, source_run_id=source_run_id,
        pointer_sha256=pointer_sha256, checkpoint=checkpoint,
        now_epoch=now_epoch, batch_size=batch_size)
    require_same_pointer()
    return output
