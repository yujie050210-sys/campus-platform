"""Trusted local launcher. Importing this module must not open the business DB."""
from __future__ import annotations

import argparse
import json
from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import socket
import sqlite3
import stat
import sys
import threading
import time
import webbrowser


@dataclass(frozen=True)
class Paths:
    root: Path
    db: Path
    files: Path
    eval: Path
    backups: Path


def _reject_links(path):
    for part in (path, *path.parents):
        if part.exists() or part.is_symlink():
            info = part.lstat()
            if part.is_symlink() or getattr(info, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400):
                raise ValueError('Workspace paths cannot contain a symbolic link or junction')
    if path.is_file() and path.stat().st_nlink > 1:
        raise ValueError('Workspace database cannot be a hard-link alias')


def launch_environment(dotenv_path=None, environ=None):
    # python-dotenv is already a pydantic-settings dependency. Import it only
    # inside launch configuration resolution, before importing application code.
    from dotenv import dotenv_values
    path = Path.cwd() / '.env' if dotenv_path is None else Path(dotenv_path)
    values = {key.upper(): value for key, value in dotenv_values(path).items() if value is not None} if path.is_file() else {}
    values.update({key.upper(): value for key, value in (os.environ if environ is None else environ).items()})
    return values


def plan_paths(demo, *, data_root=None, environ=None):
    env = os.environ if environ is None else environ
    data = Path(data_root) if data_root is not None else Path(__file__).resolve().parents[1] / 'data'
    roots = [data / 'personal', data / 'demo']
    for root in roots:
        _reject_links(root)
        _reject_links(root / 'app.db')
    personal, example = [root.resolve() for root in roots]
    if personal == example or personal.is_relative_to(example) or example.is_relative_to(personal):
        raise ValueError('Personal and demo roots must be disjoint')
    root = example if demo else personal
    paths = Paths(root, root / 'app.db', root / 'files', root / 'eval', root / 'backups')
    legacy = (data / 'app.db').resolve()
    if paths.db == legacy or (paths.db.exists() and legacy.exists() and paths.db.samefile(legacy)):
        raise ValueError('Legacy data/app.db requires explicit offline migration')
    for path in (paths.files, paths.eval, paths.backups):
        _reject_links(path)
    expected = {'DATABASE_URL': 'sqlite:///' + paths.db.as_posix(), 'FILE_STORAGE_ROOT': str(paths.files),
                'EVAL_EXPORT_DIR': str(paths.eval)}
    for name, value in expected.items():
        if name not in env or not env[name]:
            continue
        if name == 'DATABASE_URL':
            raw = env[name]
            if not raw.startswith('sqlite:///') or '?' in raw or '#' in raw or Path(raw[10:]).resolve() != paths.db:
                raise ValueError('DATABASE_URL conflicts with the selected workspace')
        elif Path(env[name]).resolve() != Path(value):
            raise ValueError(name + ' conflicts with the selected workspace')
    if env.get('DEMO_MODE', '').lower() in {'true', '1', 'yes', 'on'} and not demo:
        raise ValueError('DEMO_MODE cannot select a demo; use --demo')
    if env.get('AUTH_MODE', 'local') != 'local':
        raise ValueError('Only AUTH_MODE=local is supported')
    return paths


def inspect_existing(path, *, demo, school_id):
    """Read-only admission precedes engine imports and any automatic migration."""
    if not path.exists():
        return
    _reject_links(path)
    try:
        with sqlite3.connect(path.as_uri() + '?mode=ro', uri=True) as db:
            versions = db.execute('SELECT version_num FROM alembic_version').fetchall()
            if versions != [('0015_remove_community',)]:
                raise ValueError('OWNER_IMPORT_REQUIRED: back up and activate a verified copy offline')
            users = db.execute('SELECT id, username, status, school_id, workspace_id, workspace_generation, workspace_is_demo FROM user').fetchall()
            if len(users) != 1 or users[0][1:4] != ('local-owner', 'active', school_id) or not users[0][4] or users[0][5] < 1 or bool(users[0][6]) != demo:
                raise ValueError('OWNER_IMPORT_REQUIRED: invalid or ambiguous owner binding')
    except sqlite3.Error as exc:
        raise ValueError('OWNER_IMPORT_REQUIRED: unrecognized existing workspace') from exc


@contextmanager
def workspace_lock(root):
    """A real OS lock, retained through shutdown; a second process fails immediately."""
    lock_path = root / '.owner.lock'
    _reject_links(lock_path)
    handle = lock_path.open('a+b')
    try:
        handle.seek(0, 2)
        if handle.tell() == 0:
            handle.write(b'0')
            handle.flush()
        handle.seek(0)
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        handle.close()
        raise RuntimeError('Workspace is already open in another process') from exc
    try:
        yield
    finally:
        handle.close()


def serve(args):
    env = launch_environment()
    paths = plan_paths(args.demo, environ=env)
    dist = Path(env.get('FRONTEND_DIST') or str(Path(__file__).resolve().parents[2] / 'frontend' / 'dist')).resolve()
    if not (dist / 'index.html').is_file() or not (dist / 'assets').is_dir():
        raise ValueError('Frontend build missing: run npm ci and npm run build in frontend/')
    for item in (dist / 'index.html', dist / 'assets'):
        if not item.resolve().is_relative_to(dist):
            raise ValueError('Frontend build escapes FRONTEND_DIST')
    if paths.root == dist or paths.root.is_relative_to(dist) or dist.is_relative_to(paths.root):
        raise ValueError('Workspace and frontend build must be disjoint')
    if env.get('LISTEN_HOST', '127.0.0.1') != '127.0.0.1' or env.get('UVICORN_HOST', '127.0.0.1') != '127.0.0.1':
        raise ValueError('Only a 127.0.0.1 listener is permitted')
    if env.get('FORWARDED_ALLOW_IPS', '') or env.get('PROXY_HEADERS', '').lower() in {'true', '1'}:
        raise ValueError('External proxy mode is disabled')
    port = args.port or (8001 if args.demo else 8000)
    if env.get('ALLOWED_ORIGINS', '') not in {'', f'http://127.0.0.1:{port}'} or env.get('DESKTOP_ORIGINS', ''):
        raise ValueError('Local release accepts only its exact listener Origin')
    inspect_existing(paths.db, demo=args.demo, school_id=int(env.get('SCHOOL_ID', '3442')))
    new = not paths.db.exists()
    marker = paths.root / '.initializing'
    if marker.exists():
        raise ValueError('Incomplete workspace initialization; preserve it for recovery')
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(('127.0.0.1', port))
        listener.listen(128)
        paths.root.mkdir(parents=True, exist_ok=True)
        with workspace_lock(paths.root):
            # A competing launcher may have initialized between admission and locking.
            inspect_existing(paths.db, demo=args.demo, school_id=int(env.get('SCHOOL_ID', '3442')))
            for path in (paths.files, paths.eval, paths.backups):
                path.mkdir(parents=True, exist_ok=True)
            if new:
                marker.write_text('incomplete', encoding='ascii')
            os.environ.update(DATABASE_URL='sqlite:///' + paths.db.as_posix(), FILE_STORAGE_ROOT=str(paths.files),
                EVAL_EXPORT_DIR=str(paths.eval), DEMO_MODE='true' if args.demo else 'false',
                AUTH_MODE='local', LISTEN_PORT=str(port), FRONTEND_DIST=str(dist))
            if args.demo:
                os.environ.update(MODEL_PROVIDER='mock', LLM_API_KEY='', LLM_KEY_MASTER_SECRET='',
                                  REDIS_URL='', EMBEDDING_PROVIDER='hash', EMBEDDING_API_KEY='', EMBEDDING_BASE_URL='')
            # Imports that construct settings/engine happen only after path admission.
            import uvicorn
            from app.main import create_app
            from app.core.db import SessionLocal
            from app.auth.workspace import verify_binding
            context = {'port': port, 'demo': args.demo, 'allow_create': new}
            app = create_app(startup_context=context)
            server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=port, workers=1,
                proxy_headers=False, forwarded_allow_ips='', access_log=False, log_level='warning'))
            def open_when_ready():
                while not server.started and not server.should_exit:
                    time.sleep(0.05)
                if server.started and app.state.ready:
                    if marker.exists():
                        marker.unlink()
                    with SessionLocal() as db:
                        owner = verify_binding(db, app.state.binding)
                        ticket = app.state.tickets.issue(owner.workspace_id, owner.workspace_generation)
                    # URL fragment never enters an HTTP access log. Never print the ticket.
                    webbrowser.open(f'http://127.0.0.1:{port}/#ticket={ticket}')
            thread = threading.Thread(target=open_when_ready, daemon=True)
            thread.start()
            server.run(sockets=[listener])


def package_command(args):
    # Admission must precede importing settings or the engine. Never initialize a library.
    env = launch_environment()
    try:
        paths = plan_paths(False, environ=env)
        if (not paths.root.is_dir() or not paths.db.is_file() or not paths.files.is_dir()
                or (paths.root / '.initializing').exists() or env.get('REDIS_URL', '').strip()):
            raise ValueError('Existing offline personal workspace required')
        inspect_existing(paths.db, demo=False, school_id=int(env.get('SCHOOL_ID', '3442')))
    except (ValueError, OSError):
        raise ValueError('OWNER_IMPORT_REQUIRED')
    try:
        with workspace_lock(paths.root):
            if not paths.db.is_file() or not paths.files.is_dir() or (paths.root / '.initializing').exists():
                raise ValueError('OWNER_IMPORT_REQUIRED')
            inspect_existing(paths.db, demo=False, school_id=int(env.get('SCHOOL_ID', '3442')))
            path = Path(args.out if args.package_action == 'export' else args.path).absolute()
            try:
                _reject_links(path)
                resolved = path.resolve()
                forbidden = (paths.root.parent, Path(__file__).resolve().parents[2] / 'frontend')
                if any(resolved == p.resolve() or resolved.is_relative_to(p.resolve()) for p in forbidden):
                    raise ValueError()
                # A destination inside another personal/demo workspace is also forbidden.
                if any((p / 'app.db').exists() or (p / '.initializing').exists() for p in path.parents):
                    raise ValueError()
                if args.package_action == 'export':
                    if path.exists() or not path.parent.is_dir(): raise ValueError()
                elif not path.is_file(): raise ValueError()
            except (OSError, ValueError):
                raise ValueError('PACKAGE_IO_ERROR')
            os.environ.update(DATABASE_URL='sqlite:///' + paths.db.as_posix(), FILE_STORAGE_ROOT=str(paths.files),
                EVAL_EXPORT_DIR=str(paths.eval), DEMO_MODE='false', AUTH_MODE='local')
            from app.core.db import engine, SessionLocal
            from app.core.migrations import ensure_current
            from app.core.errors import AppError
            from app.auth.workspace import initialize_owner
            from app.knowledge.packages import actor_for, export_package, import_package, recover_package_files
            try:
                try:
                    with engine.connect() as connection:
                        result = ensure_current(connection)
                        if result.action != 'unchanged' or result.tables != 45: raise ValueError()
                except Exception as exc:
                    raise AppError('OWNER_IMPORT_REQUIRED', 'Workspace schema is not current', 422) from exc
                with SessionLocal() as db:
                    try:
                        binding = initialize_owner(db, 'personal', allow_create=False)
                    except Exception as exc:
                        raise AppError('OWNER_IMPORT_REQUIRED', 'Workspace owner binding is invalid', 422) from exc
                    actor = actor_for(db, binding)
                    db.rollback()
                    recover_package_files(SessionLocal, paths.files)
                    if args.package_action == 'export':
                        result = export_package(db, actor, args.version_id, path, description=args.description, include_public_url=args.include_public_url)
                    else:
                        mappings = {}
                        for item in args.append:
                            parts = item.split('=')
                            if len(parts) != 2 or not parts[0].startswith('d') or not parts[1].isascii() or not parts[1].isdigit() or int(parts[1]) < 1 or parts[0] in mappings:
                                raise ValueError('PACKAGE_DOCUMENT_CONFLICT')
                            mappings[parts[0]] = int(parts[1])
                        result = import_package(db, actor, path, dry_run=args.dry_run, append=mappings, binding=binding, db_factory=SessionLocal)
                return result
            finally:
                engine.dispose()
    except RuntimeError as exc:
        if 'already open' in str(exc): raise ValueError('WORKSPACE_BUSY') from exc
        raise ValueError('OWNER_IMPORT_REQUIRED') from exc


def main(argv=None):
    parser = argparse.ArgumentParser(description='Local campus workspace')
    sub = parser.add_subparsers(dest='command', required=True)
    command = sub.add_parser('serve')
    command.add_argument('--demo', action='store_true')
    command.add_argument('--port', type=int, choices=range(1, 65536), metavar='PORT')
    package = sub.add_parser('package')
    commands = package.add_subparsers(dest='package_action', required=True)
    export = commands.add_parser('export')
    export.add_argument('--version-id', type=int, action='append', required=True)
    export.add_argument('--out', required=True)
    export.add_argument('--description')
    export.add_argument('--include-public-url', action='store_true')
    load = commands.add_parser('import')
    load.add_argument('path')
    load.add_argument('--dry-run', action='store_true')
    load.add_argument('--append', action='append', default=[])
    args = parser.parse_args(argv)
    if args.command == 'package':
        try:
            print(json.dumps(package_command(args), ensure_ascii=True))
        except Exception as exc:
            code = getattr(exc, 'code', None)
            if code is None:
                code = str(exc) if isinstance(exc, ValueError) and str(exc) in {
                    'WORKSPACE_BUSY', 'OWNER_IMPORT_REQUIRED', 'WORKSPACE_STALE', 'PACKAGE_IO_ERROR', 'PACKAGE_DOCUMENT_CONFLICT'} else (
                    'PACKAGE_IO_ERROR' if isinstance(exc, OSError) else 'PACKAGE_BUILD_FAILED')
            detail = getattr(exc, 'detail', {})
            error = {'code': code, 'message': 'Offline package command failed'}
            error.update({k: v for k, v in detail.items() if k in {'doc_ref', 'member_index'}})
            parser.exit(2, json.dumps(error, ensure_ascii=True) + chr(10))
        return
    try:
        serve(args)
    except (ValueError, RuntimeError, OSError) as exc:
        parser.exit(2, str(exc) + '\n')


if __name__ == '__main__':
    main()
