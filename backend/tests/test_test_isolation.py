"""B01-01 隔离底座自检。每个节点都能在新进程单独运行，也可以倒序运行。

节点之间不存在生产者/消费者关系：每个测试自己准备并读取本测试的提交。
进程级生命周期（pytest.main 返回后恢复）用独立子进程观察，子进程只在
tmp_path 里写自己的证据文件。

子进程只选明确节点：本文件任何测试都不把包含自身的文件/目录整体交给
pytest 子进程，也不在子进程里再跑矩阵（否则 358 个子进程递归）。
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import textwrap
from contextlib import closing
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent
THIS_FILE = Path(__file__).resolve()
LIFECYCLE_TEST = "test_configured_paths_are_sandboxed"
PASSWORD = "probe-password"

# 只跑一个明确的基础节点（配置路径全部落在私有 root 内），带内嵌小插件在
# fixture 仍存活时记录本进程实际持有的 root，返回后再复核该 root 已删除。
CALLER_DRIVER = textwrap.dedent(
    """
    import json
    import os
    import sys
    import tempfile
    import traceback
    from pathlib import Path

    tests_path, node, mode, out_path = sys.argv[1], sys.argv[2], sys.argv[3], Path(sys.argv[4])
    tests_path = Path(tests_path)
    target = f"{tests_path}::{node}"


    class OwnedRootRecorder:
        # 进程内插件：只在 fixture 实际拿到值后记录本次私有 root。
        def __init__(self):
            self.owned_root = None

        def pytest_runtest_call(self, item):
            value = item.funcargs.get("b01_root")
            if value is not None:
                self.owned_root = Path(value)


    class Attach:  # 通过 pytest.main(plugins=[...]) 作为实例挂载
        @staticmethod
        def pytest_configure(config):
            config.pluginmanager.register(recorder, "b01-owned-root-recorder")


    def constructor():
        from pydantic_settings.sources.providers.dotenv import DotEnvSettingsSource
        return DotEnvSettingsSource.__dict__.get("__init__")


    def snap():
        return {"constructor": constructor(), "env": dict(os.environ),
                "cwd": os.getcwd(), "sys_path": list(sys.path)}


    temp_root = Path(tempfile.gettempdir())
    before = snap()
    before_trees = {p.name for p in temp_root.glob("b01-tests-*")}

    recorder = OwnedRootRecorder()
    second = None
    steps = []
    try:
        import pytest
        if mode == "single":
            selections = [[target, "-q", "-p", "no:cacheprovider"]]
        elif mode == "repeat":
            selections = [[target, "-q", "-p", "no:cacheprovider"],
                          [target, "-q", "-p", "no:cacheprovider"]]
        else:
            raise ValueError(mode)
    except BaseException:
        selections = []
        steps.append({"error": traceback.format_exc()})

    for index, selection in enumerate(selections):
        try:
            if index == 1:
                second = snap()
            rc = int(pytest.main(selection, plugins=[Attach]))
        except BaseException:
            steps.append({"error": traceback.format_exc()})
            break
        after_call = snap()
        steps.append({
            "selection": node,
            "rc": rc,
            "env_kept": after_call["env"] == before["env"],
            "constructor_kept": after_call["constructor"] is before["constructor"],
            "refused_is_new_process": False,
        })

    after = snap()
    created = sorted({p.name for p in temp_root.glob("b01-tests-*")} - before_trees)
    refused = steps[1:] if mode == "repeat" else []
    for step in refused:
        step["refused_is_new_process"] = step["rc"] not in (0, None)
    owned = recorder.owned_root
    payload = {
        "steps": steps,
        "second_call_kept_env": bool(second and second["env"] == after["env"]),
        "second_call_kept_constructor": bool(second and second["constructor"] is after["constructor"]),
        "boundary_had_no_owned_root": bool(second is not None and owned is not None
                                           and {p.name for p in temp_root.glob("b01-tests-*")} <= before_trees),
        "constructor_same": after["constructor"] is before["constructor"],
        "constructor_identity": {"before": id(before["constructor"]), "after": id(after["constructor"])},
        "env_equal": after["env"] == before["env"],
        "env_changed": sorted(k for k in set(after["env"]) | set(before["env"])
                              if after["env"].get(k) != before["env"].get(k)),
        "cwd_equal": after["cwd"] == before["cwd"],
        "sys_path_equal": after["sys_path"] == before["sys_path"],
        "sys_path_added": [p for p in after["sys_path"] if p not in before["sys_path"]],
        "app_modules": sorted(n for n in sys.modules if n == "app" or n.startswith("app.")),
        "owned_root": str(owned) if owned is not None else None,
        "owned_root_recorded_while_active": owned is not None,
        "owned_root_absent_after_return": owned is not None and not owned.exists(),
        "temp_trees_created": created,
        "temp_trees_alive": sorted(n for n in created if (temp_root / n).exists()),
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    """
)

# 合成调用方：已导入 app 包（数据/路径都属于调用方），并装有自己的 dotenv reader 守卫。
# 期望 conftest 在导入前拒绝，且自身构造器/守卫/文件字节完全不变。
PRELOAD_DRIVER = textwrap.dedent(
    """
    import json
    import sys
    import traceback
    from pathlib import Path
    from types import ModuleType

    data_dir, marker, node, tests_path, out_path = (sys.argv[1], sys.argv[2], sys.argv[3],
                                                   sys.argv[4], sys.argv[5])
    data_dir = Path(data_dir)
    marker = Path(marker)
    out_path = Path(out_path)

    fake = ModuleType("app")
    fake.__path__ = [str(data_dir / "app")]
    sys.modules["app"] = fake
    sys.modules["app.core"] = ModuleType("app.core")

    from pydantic_settings.sources.providers.dotenv import DotEnvSettingsSource

    original_init = DotEnvSettingsSource.__init__
    attempts = []


    def guard(self, settings_cls, *args, **kwargs):
        named = kwargs.get("env_file", args[0] if args else None)
        if named is not None:
            attempts.append(str(named))
            return None
        return original_init(self, settings_cls, *args, **kwargs)


    DotEnvSettingsSource.__init__ = guard


    def snapshot():
        return {str(p.relative_to(data_dir)): p.read_bytes() if p.is_file() else b"<dir>"
                for p in sorted(data_dir.rglob("*"))}


    before = snapshot()
    error = None
    rc = None
    try:
        import pytest
        rc = int(pytest.main([f"{tests_path}::{node}", "-q", "-p", "no:cacheprovider"]))
    except BaseException:
        error = traceback.format_exc()
    after = snapshot()
    payload = {
        "rc": rc,
        "raised": error,
        "data_unchanged": before == after,
        "needs_new_process": "新的 Python 进程" in (error or ""),
        "app_imported_by_bootstrap": sorted(n for n in sys.modules
                                            if n != "app" and n != "app.core" and n.startswith("app.")),
        "guard_attempts": attempts,
        "constructor_same": DotEnvSettingsSource.__dict__.get("__init__") is guard,
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    """
)

# 在 config 导入这一真实步骤里注入失败（patch 已安装、临时根已建立、env/sys.path 已改）。
# 期望：启动失败（rc=3），已安装的构造器/env/cwd/sys.path 全部恢复，自有 root 已删除。
FAILURE_DRIVER = textwrap.dedent(
    """
    import json
    import os
    import sys
    import tempfile
    import traceback
    from pathlib import Path

    node, tests_path, out_path = sys.argv[1], sys.argv[2], Path(sys.argv[3])

    from pydantic_settings.sources.providers.dotenv import DotEnvSettingsSource

    # 真正的库构造器（未打补丁时）——用模块函数对象在导入后立刻取样。
    true_original = DotEnvSettingsSource.__dict__.get("__init__")
    before = {"env": dict(os.environ), "cwd": os.getcwd(), "path": list(sys.path)}
    before_trees = {p.name for p in Path(tempfile.gettempdir()).glob("b01-tests-*")}
    seen = {}


    def bootstrap_fails(self, settings_cls, *args, **kwargs):
        # conftest 先把自己的 free_of_dotenv 装成 __init__，其内部再调用本函数；
        # 因此这里抛错时，补丁/root/env/sys.path 都已真实获取。
        installed = DotEnvSettingsSource.__dict__.get("__init__")
        seen["conftest_wrapper_installed"] = installed is not None and installed is not bootstrap_fails
        raise RuntimeError("independent synthetic bootstrap failure")


    error = None
    rc = None
    DotEnvSettingsSource.__init__ = bootstrap_fails
    try:
        import pytest
        rc = int(pytest.main([f"{tests_path}::{node}", "-q", "-p", "no:cacheprovider"]))
    except BaseException:
        error = traceback.format_exc()
    created = sorted({p.name for p in Path(tempfile.gettempdir()).glob("b01-tests-*")} - before_trees)
    # 语义：conftest 恢复的是它安装前捕获的那个构造器（即本驱动注入的 bootstrap_fails），
    # 因此退出后 __init__ 必须回到注入函数，且不再是 conftest 的 free_of_dotenv。
    restored = DotEnvSettingsSource.__dict__.get("__init__")
    payload = {
        "rc": rc,
        "raised": error,
        "bootstrap_reached": seen.get("conftest_wrapper_installed") is True,
        "caller_constructor_restored": restored is bootstrap_fails,
        "conftest_patch_removed": restored is not None
                                 and not restored.__qualname__.endswith("free_of_dotenv"),
        "library_ctor_untouched": true_original is not None
                                  and true_original is not bootstrap_fails,
        "env_restored": dict(os.environ) == before["env"],
        "env_changed_keys": sorted(k for k in set(os.environ) | set(before["env"])
                                   if os.environ.get(k) != before["env"].get(k)),
        "cwd_restored": os.getcwd() == before["cwd"],
        "sys_path_restored": sys.path == before["path"],
        "temp_trees_created": created,
        "temp_trees_alive": sorted(n for n in created if (Path(tempfile.gettempdir()) / n).exists()),
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    """
)


def _child_env() -> dict[str, str]:
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONUTF8"] = "1"
    return env


def _run(command: list[str]) -> subprocess.CompletedProcess[str]:
    # 子进程驱动只有明确节点选择；超时只终止本进程，驱动不会再派生子进程。
    return subprocess.run(
        command,
        cwd=str(TESTS_DIR.parents[1]),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
        env=_child_env(),
    )


def _tail(result: subprocess.CompletedProcess[str], size: int = 3000) -> str:
    return f"rc={result.returncode}\n--- stdout ---\n{result.stdout[-size:]}\n--- stderr ---\n{result.stderr[-size:]}"


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _run_driver(source: str, tmp_path: Path, name: str, args: list[str]) -> dict:
    """在独立子进程里运行一小段驱动脚本，输出路径统一追加为最后一个参数。"""
    driver = tmp_path / f"{name}_driver.py"
    driver.write_text(source, encoding="utf-8")
    out = tmp_path / f"{name}.json"
    result = _run([sys.executable, str(driver), *args, str(out)])
    assert result.returncode == 0, _tail(result)
    assert out.is_file(), f"驱动未写出结果: {out}\n{_tail(result)}"
    return _load(out)


# ---------------------------------------------------------------------------
# 功能断言：普通 DB / API / 文件 / 健康检查全部落在私有 root 内。
# ---------------------------------------------------------------------------
def test_configured_paths_are_sandboxed(b01_root: Path, b01_private_paths: dict[str, Path]) -> None:
    from app.core.config import settings

    database = Path(str(settings.database_url).removeprefix("sqlite:///")).resolve()
    files = Path(settings.file_storage_root).resolve()
    assert settings.demo_mode is False
    assert settings.model_provider == "mock"
    assert settings.allowed_origins == "http://127.0.0.1:8000"
    for path in (database, files):
        assert b01_root in path.parents, f"私有路径越界: {path}"
    assert files.is_dir()
    assert not b01_private_paths["frontend"].exists()
    assert b01_private_paths["db"] == database

    # 配置模块来自真实后端源码，而不是站点包或临时副本。
    module = sys.modules["app.core.config"]
    assert Path(module.__file__).resolve() == TESTS_DIR.parent / "app" / "core" / "config.py"

    # 数据库/上传目录都没有回落到仓库内的 data/ 或 backend/.env。
    real = [path for path in (TESTS_DIR.parent.parent / "data", TESTS_DIR.parent / ".env") if path.exists()]
    assert real == []


def test_dotenv_constructor_is_patched_without_touching_library(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, b01_original_constructor
) -> None:
    from pydantic_settings import BaseSettings
    from pydantic_settings.sources.providers.dotenv import DotEnvSettingsSource

    installed = DotEnvSettingsSource.__dict__.get("__init__")
    assert installed is not b01_original_constructor

    read_before = DotEnvSettingsSource.__dict__.get("_read_env_files")

    named: list[str] = []
    calls: list = []

    def guard(self, *args, **kwargs):  # noqa: ANN001
        calls.append(getattr(self, "env_file", None))
        if getattr(self, "env_file", None) is not None:
            named.append(str(self.env_file))
            return {}
        return read_before(self)

    canary = tmp_path / "canary.env"
    canary.write_text("CANARY_SECRET=1\n", encoding="utf-8")

    monkeypatch.setattr(DotEnvSettingsSource, "_read_env_files", guard)
    try:
        class Canary(BaseSettings):
            model_config = {"env_file": str(canary), "extra": "ignore"}
            probe: str = "default"

        values = Canary()
    finally:
        monkeypatch.setattr(DotEnvSettingsSource, "_read_env_files", read_before)

    assert values.probe == "default"
    assert all(value is None for value in calls)
    assert named == []

    direct: list[str] = []

    def strict(self, *args, **kwargs):  # noqa: ANN001
        direct.append(str(getattr(self, "env_file", None)))
        return {}

    monkeypatch.setattr(DotEnvSettingsSource, "_read_env_files", strict)
    try:
        # 直接调用“当前安装的补丁”，env_file 走位置槽位（安装版 2.16.2 的第一个可选参数）。
        patched = DotEnvSettingsSource.__new__(DotEnvSettingsSource)
        patched.__init__(BaseSettings, str(canary), env_file_encoding="utf-8")
    finally:
        monkeypatch.setattr(DotEnvSettingsSource, "_read_env_files", read_before)
    # 补丁把位置值归一为 None，库构造器只看到 None，未读取 canary；
    # 也没有因位置+关键字重复传参而 TypeError。
    assert direct == ["None"]
    assert str(canary) not in direct


def test_schema_exists_for_db_only_node(db_session) -> None:
    from sqlalchemy import text

    from app.db.models import User

    assert db_session.query(User).count() == 0
    tables = {row[0] for row in db_session.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))}
    assert {model.name for model in User.metadata.sorted_tables} <= tables


def test_foreign_keys_on_and_violation_fails(db_session, b01_db_path: Path) -> None:
    from sqlalchemy import text
    from sqlalchemy.exc import IntegrityError

    assert db_session.execute(text("PRAGMA foreign_keys")).scalar() == 1
    with pytest.raises(IntegrityError):
        db_session.execute(
            text(
                "INSERT INTO user_session (user_id, token_hash, csrf_token, created_at, expires_at, "
                "user_agent, ip_hint) VALUES (424242, 'tok', 'csrf', '2026-01-01 00:00:00', "
                "'2030-01-01 00:00:00', '', '')"
            )
        )

    db_session.rollback()
    assert db_session.execute(text("SELECT count(*) FROM user_session")).scalar() == 0
    assert db_session.execute(text("SELECT count(*) FROM user")).scalar() == 0

    with closing(sqlite3.connect(str(b01_db_path))) as observer:
        assert observer.execute("SELECT count(*) FROM user").fetchone()[0] == 0
        assert observer.execute("SELECT count(*) FROM user_session").fetchone()[0] == 0
        # 独立连接看到的正是本次私有库文件，而不是仓库内 data/ 下的库。
        database_list = observer.execute("PRAGMA database_list").fetchall()
        assert [row[1] for row in database_list] == ["main"]
        assert Path(database_list[0][2]).resolve() == b01_db_path.resolve()


def test_api_and_global_commit_visible_to_separate_connection(
    db_session, client, b01_db_path: Path
) -> None:
    from app.auth.service import hash_password
    from app.core.db import SessionLocal
    from app.db.models import User

    # 本测试自己的提交（适配器挂在外层事务上：测试内可见，且不依赖别的测试）。
    db_session.add(
        User(username="api_probe", password_hash=hash_password(PASSWORD), display_name="接口", school_id=3442, workspace_id=str(__import__('uuid').uuid4()))
    )
    db_session.commit()
    user_id = db_session.query(User).filter_by(username="api_probe").one().id

    with SessionLocal() as outside:
        outside.add(User(username="factory_probe", password_hash=hash_password(PASSWORD), school_id=3442, workspace_id=str(__import__('uuid').uuid4())))
        outside.commit()

    login = __import__('tests.owner_support', fromlist=['launch_response']).launch_response(client, "api_probe")
    assert login.status_code == 200
    assert login.json()["user"]["id"] == user_id
    assert client.app.state.binding.is_demo is False
    assert client.get("/api/v1/today").status_code == 200

    with closing(sqlite3.connect(str(b01_db_path))) as observer:
        names = {row[0] for row in observer.execute("SELECT username FROM user")}
        sessions = observer.execute("SELECT count(*) FROM user_session").fetchone()[0]

    assert names >= {"api_probe", "factory_probe"}
    assert sessions >= 1


def test_next_node_starts_empty(db_session, b01_db_path: Path) -> None:
    from app.db.models import User, UserSession

    # 独立连接直接看磁盘：上一个节点留下的库文件已被删除并重建为空库。
    assert db_session.query(User).count() == 0
    assert db_session.query(UserSession).count() == 0

    with closing(sqlite3.connect(str(b01_db_path))) as observer:
        assert observer.execute("SELECT count(*) FROM user").fetchone()[0] == 0


def test_private_file_tree_is_used(client, b01_files_dir: Path) -> None:
    from app.core.config import settings

    client.get("/health/live")
    files = b01_files_dir
    assert Path(settings.file_storage_root).resolve() == files.resolve()
    assert (TESTS_DIR.parent / "data" / "files").resolve() != files.resolve()


def test_client_health_ok_with_mock_and_no_external_model(client) -> None:
    live = client.get("/health/live")
    ready = client.get("/health/ready")

    assert live.status_code == 200
    assert live.json()["provider"] == "mock"
    assert live.json()["model_calls"] == 0
    assert ready.status_code == 200
    assert ready.json() == {"status": "ok", "database": "up", "provider": "mock", "exports": "ready"}


# ---------------------------------------------------------------------------
# 进程级生命周期：独立子进程 + 明确单节点，不把本文件整体交给 pytest。
# ---------------------------------------------------------------------------
def test_pytest_main_returns_restored_process(tmp_path: Path) -> None:
    payload = _run_driver(
        CALLER_DRIVER, tmp_path, "caller_single", [str(THIS_FILE), LIFECYCLE_TEST, "single"]
    )

    assert payload["steps"][0]["rc"] == 0, payload["steps"][0]
    assert payload["constructor_same"] is True, payload["constructor_identity"]
    assert payload["env_equal"] is True, payload["env_changed"]
    assert payload["cwd_equal"] is True
    assert payload["sys_path_equal"] is True, payload["sys_path_added"]
    # fixture 活跃期间记录到本次实际 root；pytest.main 返回后该 root 已不存在，
    # 而“前后 glob 差集”不要求非空（即时清理本来就合法为空）。
    assert payload["owned_root_recorded_while_active"] is True
    assert payload["owned_root_absent_after_return"] is True, payload["owned_root"]
    assert payload["temp_trees_alive"] == [], payload["temp_trees_created"]
    # 不清理 sys.modules：app 模块可以保留，只在返回后闲置。
    assert isinstance(payload["app_modules"], list)


def test_repeat_pytest_main_in_same_process_refused(tmp_path: Path) -> None:
    payload = _run_driver(
        CALLER_DRIVER, tmp_path, "caller_repeat", [str(THIS_FILE), LIFECYCLE_TEST, "repeat"]
    )

    assert [step["rc"] for step in payload["steps"]] == [0, 3], payload["steps"]
    assert payload["steps"][1]["refused_is_new_process"] is True
    # 第二次调用被拒绝且没有改动调用方状态。
    assert payload["second_call_kept_env"] is True
    assert payload["second_call_kept_constructor"] is True
    assert payload["constructor_same"] is True
    assert payload["env_equal"] is True
    assert payload["temp_trees_alive"] == [], payload["temp_trees_created"]


def test_preloaded_app_refused_without_touching_caller_files(tmp_path: Path) -> None:
    data_dir = tmp_path / "caller_data"
    (data_dir / "app").mkdir(parents=True)
    (data_dir / "app" / "core").mkdir(parents=True)
    (data_dir / "app" / "__init__.py").write_bytes(b"# caller app\n")
    db_file = data_dir / "caller.db"
    db_file.write_bytes(b"caller-database-bytes")
    marker = data_dir / "caller.marker"
    marker.write_bytes(b"caller-marker-bytes")

    payload = _run_driver(
        PRELOAD_DRIVER, tmp_path, "preload",
        [str(data_dir), str(marker), LIFECYCLE_TEST, str(THIS_FILE)],
    )

    # pytest.main 把启动异常记成 INTERNALERROR 并返回 rc=3（不向上抛），
    # 因此“拒绝”的证据是 rc 非零且调用方自身状态/字节不变。
    assert payload["rc"] == 3, payload["raised"]
    assert payload["data_unchanged"] is True
    assert payload["app_imported_by_bootstrap"] == []
    assert payload["guard_attempts"] == []
    assert payload["constructor_same"] is True
    assert db_file.read_bytes() == b"caller-database-bytes"
    assert marker.read_bytes() == b"caller-marker-bytes"


def test_bootstrap_failure_restores_partial_state(tmp_path: Path) -> None:
    payload = _run_driver(
        FAILURE_DRIVER, tmp_path, "bootstrap_failure", [LIFECYCLE_TEST, str(THIS_FILE)]
    )

    # 启动失败必须是失败：pytest 内部错误 rc=3，而不是 0。
    assert payload["rc"] == 3, payload["raised"]
    assert payload["bootstrap_reached"] is True
    assert payload["caller_constructor_restored"] is True
    assert payload["conftest_patch_removed"] is True
    assert payload["env_restored"] is True, payload["env_changed_keys"]
    assert payload["cwd_restored"] is True
    assert payload["sys_path_restored"] is True
    # 本次创建的 root 在 pytest.main 返回前被删除，且不残留。
    assert payload["temp_trees_alive"] == [], payload["temp_trees_created"]
