import ast
from pathlib import Path

import pytest


def test_cli_only_imports_standard_library_at_module_level():
    tree = ast.parse((Path(__file__).resolve().parents[1] / 'app/cli.py').read_text(encoding='utf-8'))
    import sys
    for node in tree.body:
        if isinstance(node, ast.Import):
            assert all(n.name.split('.')[0] in sys.stdlib_module_names for n in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.module.split('.')[0] in sys.stdlib_module_names


def test_paths_are_separate_and_environment_conflicts_fail_before_creation(tmp_path):
    from app.cli import plan_paths
    personal = plan_paths(False, data_root=tmp_path / 'data', environ={})
    demo = plan_paths(True, data_root=tmp_path / 'data', environ={})
    assert personal.root != demo.root
    assert not personal.root.exists() and not demo.root.exists()
    assert personal.db.name == 'app.db' and demo.root.name == 'demo'
    with pytest.raises(ValueError, match='DATABASE_URL'):
        plan_paths(False, data_root=tmp_path / 'data', environ={'DATABASE_URL': 'sqlite:///old/app.db'})
    assert not personal.root.exists()


def test_cli_rejects_linked_roots(tmp_path):
    from app.cli import plan_paths
    data = tmp_path / 'data'
    data.mkdir()
    other = tmp_path / 'other'
    other.mkdir()
    try:
        (data / 'personal').symlink_to(other, target_is_directory=True)
    except OSError:
        import os
        import subprocess
        if os.name != 'nt':
            raise
        result = subprocess.run(['cmd', '/c', 'mklink', '/J', str(data / 'personal'), str(other)], capture_output=True)
        if result.returncode:
            pytest.skip('neither symlinks nor junctions are available for this user')
    with pytest.raises(ValueError, match='link'):
        plan_paths(False, data_root=data, environ={})


def test_existing_legacy_database_is_refused_readonly(tmp_path):
    import sqlite3
    from app.cli import inspect_existing
    path = tmp_path / 'app.db'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE alembic_version(version_num VARCHAR(32) PRIMARY KEY)')
        db.execute("INSERT INTO alembic_version VALUES('0014_m4b_community')")
    before = path.read_bytes()
    with pytest.raises(ValueError, match='OWNER_IMPORT_REQUIRED'):
        inspect_existing(path, demo=False, school_id=3442)
    assert path.read_bytes() == before


def test_dotenv_conflicts_are_admitted_before_directory_creation(tmp_path):
    from app.cli import launch_environment, plan_paths
    config = tmp_path / '.env'
    config.write_text('AUTH_MODE=remote\nDATABASE_URL=sqlite:///old.db\n', encoding='utf-8')
    env = launch_environment(config, environ={})
    with pytest.raises(ValueError):
        plan_paths(False, data_root=tmp_path / 'data', environ=env)
    assert not (tmp_path / 'data').exists()
    config.write_text('AUTH_MODE=remote\n', encoding='utf-8')
    env = launch_environment(config, environ={'AUTH_MODE': 'local'})
    assert plan_paths(False, data_root=tmp_path / 'data', environ=env).root.name == 'personal'


@pytest.mark.parametrize('name,value', [('database_url', 'sqlite:///old.db'), ('auth_mode', 'remote')])
def test_lowercase_dotenv_uses_same_case_insensitive_admission(tmp_path, name, value):
    from app.cli import launch_environment, plan_paths
    path = tmp_path / '.env'
    path.write_text(name + '=' + value + '\n', encoding='utf-8')
    with pytest.raises(ValueError):
        plan_paths(False, data_root=tmp_path / 'data', environ=launch_environment(path, environ={}))
    assert not (tmp_path / 'data').exists()


def test_workspace_lock_excludes_another_process_and_releases(tmp_path):
    import subprocess
    import sys
    from app.cli import workspace_lock
    script = "from pathlib import Path\nfrom app.cli import workspace_lock\nimport sys\nwith workspace_lock(Path(sys.argv[1])):\n print('locked')\n"
    args = [sys.executable, '-c', script, str(tmp_path)]
    backend = Path(__file__).resolve().parents[1]
    with workspace_lock(tmp_path):
        blocked = subprocess.run(args, cwd=backend, capture_output=True, text=True)
        assert blocked.returncode != 0 and 'already open' in blocked.stderr
    released = subprocess.run(args, cwd=backend, capture_output=True, text=True)
    assert released.returncode == 0 and released.stdout.strip() == 'locked'
