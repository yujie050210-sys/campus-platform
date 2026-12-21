#!/usr/bin/env bash
set -euo pipefail
umask 077
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
DEPLOY_DIR="$(cd -- "$SCRIPT_DIR/.." && pwd)"
ROOT="$(cd -- "$DEPLOY_DIR/.." && pwd)"
ENV_FILE="${ENV_FILE:-$DEPLOY_DIR/.env.example}"
COMPOSE_FILE="${COMPOSE_FILE:-$DEPLOY_DIR/docker-compose.yml}"
PROJECT="${PROJECT:-m1c2}"
EXPECTED_HEAD="${EXPECTED_HEAD:-0015_remove_community}"
EXPECTED_TABLES="${EXPECTED_TABLES:-45}"
EXPECTED_SCHOOLS="${EXPECTED_SCHOOLS:-2593}"
dc() { (cd "$ROOT" && MSYS_NO_PATHCONV=1 docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" -p "$PROJECT" "$@"); }

VERIFY=0
REMOTE_MODE=none
for arg in "$@"; do
    case "$arg" in
        --verify-restore) VERIFY=1 ;;
        --no-remote) REMOTE_MODE=none ;;
        --dry-run-remote) REMOTE_MODE=dry ;;
        --remote) REMOTE_MODE=explicit ;;
        *) printf 'Unknown argument: %s\n' "$arg" >&2; exit 2 ;;
    esac
done

# Read data, never execute an env file as shell code. Runtime overrides win.
while IFS='=' read -r key value || [[ -n "$key" ]]; do
    value="${value%$'\r'}"
    case "$key" in
        POSTGRES_USER) POSTGRES_USER="${POSTGRES_USER-$value}" ;;
        POSTGRES_DB) POSTGRES_DB="${POSTGRES_DB-$value}" ;;
        BACKUP_DIR) BACKUP_DIR="${BACKUP_DIR-$value}" ;;
        RETENTION_DAYS) RETENTION_DAYS="${RETENTION_DAYS-$value}" ;;
        RCLONE_REMOTE) RCLONE_REMOTE="${RCLONE_REMOTE-$value}" ;;
        EVAL_EXPORT_DIR) EVAL_EXPORT_DIR="${EVAL_EXPORT_DIR-$value}" ;;
    esac
done < "$ENV_FILE"
: "${POSTGRES_USER:?POSTGRES_USER missing}"
: "${POSTGRES_DB:?POSTGRES_DB missing}"
BACKUP_DIR="${BACKUP_DIR:-/data/backups}"
RETENTION_DAYS="${RETENTION_DAYS:-14}"
RCLONE_REMOTE="${RCLONE_REMOTE:-}"
EVAL_EXPORT_DIR="${EVAL_EXPORT_DIR:-/data/eval}"
EVAL_EXPECTED_OWNER="${EVAL_EXPECTED_OWNER:-app}"
[[ "$EVAL_EXPORT_DIR" == /* && "$EVAL_EXPORT_DIR" != / && "/$EVAL_EXPORT_DIR/" != *'/../'* ]] || { echo 'EVAL_EXPORT_DIR must be an absolute non-root path without traversal' >&2; exit 2; }
[[ "$EXPECTED_TABLES" =~ ^[0-9]+$ && "$EXPECTED_SCHOOLS" =~ ^[0-9]+$ ]] || { echo 'Expected table/school counts must be nonnegative integers' >&2; exit 2; }
[[ "$RETENTION_DAYS" =~ ^[0-9]+$ ]] || { echo 'RETENTION_DAYS must be a nonnegative integer' >&2; exit 2; }
# pg_dump and volume snapshots are separate operations. This acknowledgement
# means the caller has stopped external writes and scheduler jobs while keeping
# the API container available for exec; .export.lock alone is not a DB snapshot.
[[ "${BACKUP_QUIESCENT:-0}" == 1 ]] || { echo 'Set BACKUP_QUIESCENT=1 only after pausing external writes and scheduler jobs' >&2; exit 2; }
mkdir -p -- "$BACKUP_DIR"
BACKUP_DIR="$(cd -- "$BACKUP_DIR" && pwd)"
TS="$(date -u +%Y%m%dT%H%M%S)-$(date -u +%N)-$$"
DB_TMP="$BACKUP_DIR/db-$TS.dump.tmp"
FILES_TMP="$BACKUP_DIR/files-$TS.tar.tmp"
DB_FINAL="$BACKUP_DIR/db-$TS.dump"
FILES_FINAL="$BACKUP_DIR/files-$TS.tar"
EVAL_TMP="$BACKUP_DIR/eval-$TS.tar.tmp"
EVAL_FINAL="$BACKUP_DIR/eval-$TS.tar"
EVAL_MANIFEST_TMP="$BACKUP_DIR/eval-$TS.json.tmp"
EVAL_MANIFEST_FINAL="$BACKUP_DIR/eval-$TS.json"
EVAL_PRESENT=0
EVAL_RESTORE_DIR=""
FILES_RESTORE_DIR=""
RESTORE_DB=""
RESTORE_DIR=""
cleanup() {
    local code=$?
    trap - EXIT
    if [[ -n "$EVAL_RESTORE_DIR" ]]; then
        if ! dc exec -T api python -c 'import pathlib,shutil,sys; p=pathlib.Path(sys.argv[1]); assert p.parent == pathlib.Path("/tmp") and p.name.startswith("m4b-eval-restore-"); shutil.rmtree(p)' "$EVAL_RESTORE_DIR"; then
            echo 'Failed to remove temporary evaluation restore directory' >&2
            code=1
        fi
    fi
    if [[ -n "$FILES_RESTORE_DIR" ]]; then
        if ! dc exec -T api python -c 'import pathlib,shutil,sys; p=pathlib.Path(sys.argv[1]); assert p.parent == pathlib.Path("/tmp") and p.name.startswith("m4b-files-restore-"); shutil.rmtree(p)' "$FILES_RESTORE_DIR"; then
            echo 'Failed to remove temporary files restore directory' >&2
            code=1
        fi
    fi
    if [[ -n "$RESTORE_DB" ]]; then
        if ! dc exec -T postgres dropdb --if-exists -U "$POSTGRES_USER" "$RESTORE_DB"; then
            echo "Failed to drop temporary restore database: $RESTORE_DB" >&2
            code=1
        fi
    fi
    if [[ -n "$RESTORE_DIR" ]]; then
        local resolved_restore
        resolved_restore="$(cd -- "$RESTORE_DIR" && pwd)" || code=1
        case "${resolved_restore:-}" in
            "$BACKUP_DIR"/restore-"$TS".*) rm -rf -- "$resolved_restore" ;;
            *) echo 'Refusing to remove restore directory outside this backup run' >&2; code=1 ;;
        esac
    fi
    rm -f -- "$DB_TMP" "$FILES_TMP" "$EVAL_TMP" "$EVAL_MANIFEST_TMP" "$BACKUP_DIR/db-$TS.list.tmp" "$BACKUP_DIR/files-$TS.list.tmp"
    exit "$code"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# Absence is not a successful empty eval backup. Fail closed for dangling links,
# inaccessible directories and non-directory paths; never create the eval root.
EVAL_CHECK_CODE="$(cat <<'PY'
import os, pathlib, pwd, stat, sys
root = pathlib.Path(sys.argv[1])
try:
    info = root.lstat()
except FileNotFoundError:
    print('ABSENT')
    raise SystemExit(0)
owner = pwd.getpwnam(sys.argv[2])
if not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o700 or (info.st_uid, info.st_gid) != (owner.pw_uid, owner.pw_gid):
    raise RuntimeError('eval root must be an app-owned 0700 directory')
print('PRESENT')
PY
)"
eval_state="$(dc exec -T api python -c "$EVAL_CHECK_CODE" "$EVAL_EXPORT_DIR" "$EVAL_EXPECTED_OWNER")"
case "$eval_state" in
    PRESENT) EVAL_PRESENT=1 ;;
    ABSENT)
        printf 'EVAL_BACKUP_SKIPPED reason=absent path=%s\n' "$EVAL_EXPORT_DIR"
        ;;
    *) echo 'Could not determine evaluation directory state' >&2; exit 1 ;;
esac

dc exec -T postgres pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc > "$DB_TMP"
dc exec -T postgres pg_restore -l < "$DB_TMP" > "$BACKUP_DIR/db-$TS.list.tmp"
dc exec -T api sh -lc "tar -C /data/files -cf - ." > "$FILES_TMP"
tar -tf "$FILES_TMP" > "$BACKUP_DIR/files-$TS.list.tmp"
if (( EVAL_PRESENT )); then
    # Hash, validate and archive the exact same bytes while the shared lock is
    # held. The archive contains only ordinary files/directories, no links.
    EVAL_SNAPSHOT_CODE="$(cat <<'PY'
import errno, fcntl, hashlib, io, json, os, pathlib, pwd, signal, stat, sys, tarfile, time
signal.alarm(900)  # Bound the snapshot itself as well as the 60s lock wait.
root = pathlib.Path(sys.argv[1])
owner = pwd.getpwnam(sys.argv[2])
fd = os.open(root / '.export.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
lock = os.fdopen(fd, 'r+b')
deadline = time.monotonic() + 60
while True:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        break
    except OSError as exc:
        if exc.errno not in (errno.EACCES, errno.EAGAIN) or time.monotonic() >= deadline:
            raise
        time.sleep(0.05)
entries = []
with tarfile.open(fileobj=sys.stdout.buffer, mode='w|') as archive:
    for path in [root, *sorted(root.rglob('*'))]:
        info = path.lstat()
        relative = '.' if path == root else path.relative_to(root).as_posix()
        if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
            raise RuntimeError('eval snapshot rejects symlinks and special files')
        mode = 0o700 if stat.S_ISDIR(info.st_mode) else 0o600
        if stat.S_IMODE(info.st_mode) != mode or (info.st_uid, info.st_gid) != (owner.pw_uid, owner.pw_gid):
            raise RuntimeError('eval snapshot permissions/owner mismatch: ' + relative)
        item = {'path': relative, 'kind': 'dir' if path.is_dir() else 'file', 'mode': format(mode, '04o'), 'uid': info.st_uid, 'gid': info.st_gid}
        header = tarfile.TarInfo('data/' + relative)
        header.uid, header.gid, header.uname, header.gname, header.mode, header.mtime = info.st_uid, info.st_gid, owner.pw_name, owner.pw_name, mode, int(info.st_mtime)
        if path.is_dir():
            header.type = tarfile.DIRTYPE
            archive.addfile(header)
        else:
            data = path.read_bytes()
            item['sha256'] = hashlib.sha256(data).hexdigest()
            item['size'] = len(data)
            header.size = len(data)
            archive.addfile(header, io.BytesIO(data))
        entries.append(item)
    manifest = {'version': 1, 'source': str(root), 'owner': owner.pw_name, 'uid': owner.pw_uid, 'gid': owner.pw_gid, 'entries': entries}
    data = json.dumps(manifest, ensure_ascii=False, sort_keys=True).encode('utf-8') + b'\n'
    header = tarfile.TarInfo('eval-manifest.json')
    header.mode, header.uid, header.gid, header.size = 0o600, owner.pw_uid, owner.pw_gid, len(data)
    archive.addfile(header, io.BytesIO(data))
PY
)"
    dc exec -T api python -c "$EVAL_SNAPSHOT_CODE" "$EVAL_EXPORT_DIR" "$EVAL_EXPECTED_OWNER" > "$EVAL_TMP"
    tar -tf "$EVAL_TMP" >/dev/null
    tar -xOf "$EVAL_TMP" eval-manifest.json > "$EVAL_MANIFEST_TMP"
fi
# Publish no final artifact until every requested archive has been built and
# structurally listed. Renames are individual; a crash between them is partial.
mv -- "$DB_TMP" "$DB_FINAL"
mv -- "$FILES_TMP" "$FILES_FINAL"
if (( EVAL_PRESENT )); then
    mv -- "$EVAL_TMP" "$EVAL_FINAL"
    mv -- "$EVAL_MANIFEST_TMP" "$EVAL_MANIFEST_FINAL"
    printf 'EVAL_ARCHIVE=%s\nEVAL_MANIFEST=%s\n' "$EVAL_FINAL" "$EVAL_MANIFEST_FINAL"
fi
rm -f -- "$BACKUP_DIR/db-$TS.list.tmp" "$BACKUP_DIR/files-$TS.list.tmp"
printf 'DB_ARCHIVE=%s\nFILES_ARCHIVE=%s\n' "$DB_FINAL" "$FILES_FINAL"

if (( VERIFY )); then
    : "${PROBE_TASK_ID:?--verify-restore requires PROBE_TASK_ID}"
    : "${PROBE_FILE_PATH:?--verify-restore requires PROBE_FILE_PATH}"
    : "${PROBE_FILE_SHA256:?--verify-restore requires PROBE_FILE_SHA256}"
    [[ "$PROBE_TASK_ID" =~ ^[0-9]+$ ]] || { echo 'Invalid PROBE_TASK_ID' >&2; exit 2; }
    [[ "$PROBE_FILE_SHA256" =~ ^[0-9a-f]{64}$ ]] || { echo 'Invalid PROBE_FILE_SHA256' >&2; exit 2; }
    case "$PROBE_FILE_PATH" in
        /data/files/*) relative="${PROBE_FILE_PATH#/data/files/}" ;;
        *) echo 'Probe file must be below /data/files/' >&2; exit 2 ;;
    esac
    [[ "/$relative/" != *'/../'* && "$relative" != /* ]] || { echo 'Unsafe probe path' >&2; exit 2; }
    RESTORE_DB="${PROJECT}_restore_$(date -u +%s)_$$_$RANDOM"
    dc exec -T postgres createdb -U "$POSTGRES_USER" "$RESTORE_DB"
    dc exec -T postgres pg_restore --exit-on-error --no-owner -U "$POSTGRES_USER" -d "$RESTORE_DB" < "$DB_FINAL"
    query() { dc exec -T postgres psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$RESTORE_DB" -Atc "$1"; }
    [[ "$(query 'select version_num from alembic_version')" == "$EXPECTED_HEAD" ]]
    [[ "$(query "select count(*) from information_schema.tables where table_schema='public' and table_type='BASE TABLE' and table_name<>'alembic_version'")" == "$EXPECTED_TABLES" ]]
    [[ "$(query 'select count(*) from school')" == "$EXPECTED_SCHOOLS" ]]
    [[ "$(query "select count(*) from study_task where id=$PROBE_TASK_ID")" == '1' ]]
    query "select id, title, sync_seq from study_task where id=$PROBE_TASK_ID"
    FILES_RESTORE_DIR="$(dc exec -T api python -c 'import tempfile; print(tempfile.mkdtemp(prefix="m4b-files-restore-", dir="/tmp"))')"
    FILES_RESTORE_CODE="$(cat <<'PY'
import hashlib, os, pathlib, stat, sys, tarfile
root = pathlib.Path(sys.argv[1])
probe = pathlib.PurePosixPath(sys.argv[2])
assert root.parent == pathlib.Path('/tmp') and root.name.startswith('m4b-files-restore-')
assert not probe.is_absolute() and '..' not in probe.parts
seen = set()
with tarfile.open(fileobj=sys.stdin.buffer, mode='r|') as archive:
    for member in archive:
        relative = pathlib.PurePosixPath(member.name)
        if relative.is_absolute() or '..' in relative.parts or not (member.isdir() or member.isfile()):
            raise RuntimeError('unsafe files archive member')
        key = relative.as_posix()
        if key in seen:
            raise RuntimeError('duplicate files archive member')
        seen.add(key)
        target = root.joinpath(*relative.parts)
        if target.resolve() != root and root not in target.resolve().parents:
            raise RuntimeError('files restore escapes isolated target')
        if member.isdir():
            target.mkdir(parents=True, exist_ok=True, mode=0o700)
        else:
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with archive.extractfile(member) as source, os.fdopen(fd, 'wb') as destination:
                for chunk in iter(lambda: source.read(1024 * 1024), b''):
                    destination.write(chunk)
target = root.joinpath(*probe.parts)
assert stat.S_ISREG(target.lstat().st_mode), 'probe is not a regular restored file'
with target.open('rb') as stream:
    digest = hashlib.file_digest(stream, 'sha256').hexdigest()
assert digest == sys.argv[3], 'restored file SHA256 mismatch'
print(digest)
PY
)"
    digest="$(dc exec -T api python -c "$FILES_RESTORE_CODE" "$FILES_RESTORE_DIR" "$relative" "$PROBE_FILE_SHA256" < "$FILES_FINAL")"
    [[ "$digest" == "$PROBE_FILE_SHA256" ]]
    printf 'RESTORE_OK db=%s head=%s tables=%s schools=%s task_id=%s file_sha256=%s\n' "$RESTORE_DB" "$EXPECTED_HEAD" "$EXPECTED_TABLES" "$EXPECTED_SCHOOLS" "$PROBE_TASK_ID" "$digest"
    if (( EVAL_PRESENT )); then
        EVAL_RESTORE_DIR="$(dc exec -T api python -c 'import tempfile; print(tempfile.mkdtemp(prefix="m4b-eval-restore-", dir="/tmp"))')"
        EVAL_RESTORE_CODE="$(cat <<'PY'
import hashlib, json, os, pathlib, pwd, stat, sys, tarfile
root = pathlib.Path(sys.argv[1])
owner = pwd.getpwnam(sys.argv[2])
assert root.parent == pathlib.Path('/tmp') and root.name.startswith('m4b-eval-restore-')
with tarfile.open(fileobj=sys.stdin.buffer, mode='r|') as archive:
    for member in archive:
        if member.name == 'eval-manifest.json':
            continue
        name = pathlib.PurePosixPath(member.name)
        if not name.parts or name.parts[0] != 'data':
            raise RuntimeError('unexpected eval archive member')
        relative = pathlib.PurePosixPath(*name.parts[1:])
        if relative.is_absolute() or '..' in relative.parts or not (member.isdir() or member.isfile()):
            raise RuntimeError('unsafe eval archive member')
        target = root.joinpath(*relative.parts)
        if member.isdir():
            target.mkdir(parents=True, exist_ok=True, mode=0o700)
        else:
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with archive.extractfile(member) as source, target.open('xb') as destination:
                for chunk in iter(lambda: source.read(1024 * 1024), b''):
                    destination.write(chunk)
        os.chmod(target, member.mode)
        info = target.stat()
        if (info.st_uid, info.st_gid) != (member.uid, member.gid):
            raise RuntimeError('restored eval owner differs from archived owner')
PY
)"
        dc exec -T api python -c "$EVAL_RESTORE_CODE" "$EVAL_RESTORE_DIR" "$EVAL_EXPECTED_OWNER" < "$EVAL_FINAL"
        EVAL_VERIFY_CODE="$(cat <<'PY'
import hashlib, json, pathlib, pwd, stat, sys
root = pathlib.Path(sys.argv[1])
owner = pwd.getpwnam(sys.argv[2])
manifest = json.load(sys.stdin)
actual = {'.', *(p.relative_to(root).as_posix() for p in root.rglob('*'))}
assert actual == {entry['path'] for entry in manifest['entries']}, 'restored eval member set mismatch'
for entry in manifest['entries']:
    target = root / entry['path']
    info = target.lstat()
    is_dir = entry['kind'] == 'dir'
    assert (stat.S_ISDIR(info.st_mode) if is_dir else stat.S_ISREG(info.st_mode)), 'restored eval type mismatch'
    assert stat.S_IMODE(info.st_mode) == (0o700 if is_dir else 0o600), 'restored eval mode mismatch'
    assert (info.st_uid, info.st_gid) == (manifest['uid'], manifest['gid']) == (owner.pw_uid, owner.pw_gid), 'restored eval owner mismatch'
    if not is_dir:
        assert target.stat().st_size == entry['size'], 'restored eval size mismatch'
        assert hashlib.sha256(target.read_bytes()).hexdigest() == entry['sha256'], 'restored eval hash mismatch'
print('EVAL_RESTORE_OK entries=' + str(len(actual)) + ' directories=0700 files=0600 owner=' + owner.pw_name)
PY
)"
        dc exec -T api python -c "$EVAL_VERIFY_CODE" "$EVAL_RESTORE_DIR" "$EVAL_EXPECTED_OWNER" < "$EVAL_MANIFEST_FINAL"
    else
        echo 'EVAL_RESTORE_SKIPPED reason=source_absent (no evaluation backup exists)'
    fi
fi

# Never delete old archives before DB/files/optional eval and requested restore pass.
find "$BACKUP_DIR" -maxdepth 1 -type f \( -name 'db-*.dump' -o -name 'files-*.tar' -o -name 'eval-*.tar' -o -name 'eval-*.json' \) -mtime "+$RETENTION_DAYS" -print -delete
case "$REMOTE_MODE" in
    none) echo 'REMOTE_DISABLED' ;;
    dry)
        printf 'DRY_RUN: rclone copy %q %q --include %q\n' "$BACKUP_DIR" "${RCLONE_REMOTE:-REMOTE_UNCONFIGURED}/db" 'db-*.dump'
        printf 'DRY_RUN: rclone copyto %q %q\n' "$FILES_FINAL" "${RCLONE_REMOTE:-REMOTE_UNCONFIGURED}/files/$(basename -- "$FILES_FINAL")"
        if (( EVAL_PRESENT )); then
            printf 'DRY_RUN: rclone copyto %q %q\n' "$EVAL_FINAL" "${RCLONE_REMOTE:-REMOTE_UNCONFIGURED}/eval/$(basename -- "$EVAL_FINAL")"
            printf 'DRY_RUN: rclone copyto %q %q\n' "$EVAL_MANIFEST_FINAL" "${RCLONE_REMOTE:-REMOTE_UNCONFIGURED}/eval/$(basename -- "$EVAL_MANIFEST_FINAL")"
        fi
        ;;
    explicit)
        : "${RCLONE_REMOTE:?--remote requires an explicit RCLONE_REMOTE}"
        if command -v rclone >/dev/null 2>&1; then
            rclone copy "$BACKUP_DIR" "$RCLONE_REMOTE/db" --include 'db-*.dump'
            rclone copyto "$FILES_FINAL" "$RCLONE_REMOTE/files/$(basename -- "$FILES_FINAL")"
            if (( EVAL_PRESENT )); then
                rclone copyto "$EVAL_FINAL" "$RCLONE_REMOTE/eval/$(basename -- "$EVAL_FINAL")"
                rclone copyto "$EVAL_MANIFEST_FINAL" "$RCLONE_REMOTE/eval/$(basename -- "$EVAL_MANIFEST_FINAL")"
            fi
        else
            echo 'rclone unavailable; local backups retained and explicit remote request failed' >&2
            exit 1
        fi
        ;;
esac
