"""Durable, root-confined demo cleanup after a committed reset."""
import json

from sqlalchemy import select

from app.core.storage import storage
from app.db.models import DocumentVersion, MutationRecord, User

ACTION = 'system.demo.gc'


def plan_cleanup(db, owner, key, export_dir):
    from app.admin.eval_candidates import _manifest
    files = []
    for value in db.scalars(select(DocumentVersion.file_path).where(DocumentVersion.file_path != '')):
        # Normalize old absolute keys only after enforcing the configured root.
        files.append(storage.resolve(value).relative_to(storage.root).as_posix())
    plan = {'files': sorted(set(files)), 'batches': sorted(_manifest(export_dir))}
    db.add(MutationRecord(user_id=owner.id, action=ACTION, key=key, request_hash='',
                          result_json=json.dumps(plan), status='active'))
    db.flush()


def recover_cleanup(db, export_dir):
    """Caller holds export_lock and the workspace maintenance/startup barrier."""
    from app.admin.eval_candidates import clear_quarantined_batch, sync_retractions_file
    owner = db.scalar(select(User))
    if owner is None or not owner.workspace_is_demo:
        return 0
    rows = list(db.scalars(select(MutationRecord).where(MutationRecord.user_id == owner.id,
        MutationRecord.action == ACTION, MutationRecord.status == 'active')))
    referenced = {storage.resolve(key) for key in db.scalars(select(DocumentVersion.file_path)) if key}
    pending = 0
    for row in rows:
        plan = json.loads(row.result_json)
        failed_files, failed_batches = [], []
        for key in plan['files']:
            try:
                if storage.resolve(key) in referenced:
                    continue
                if storage.delete(key) == 'failed':
                    failed_files.append(key)
            except (OSError, ValueError):
                failed_files.append(key)
        for batch in plan['batches']:
            try:
                clear_quarantined_batch(export_dir, batch)
            except OSError:
                failed_batches.append(batch)
        try:
            sync_retractions_file(db, export_dir)
        except OSError:
            # Keep a durable plan even if only the derived retractions file failed.
            pending += 1
            continue
        if failed_files or failed_batches:
            row.result_json = json.dumps({'files': failed_files, 'batches': failed_batches})
            pending += 1
        else:
            db.delete(row)
    db.commit()
    return pending
