"""B01-01 后端测试底座：每个测试只在本次临时目录里的空库和空文件目录上运行。

冻结设计：普通生产引擎/QueuePool/SessionLocal；每测试重建临时 SQLite 文件；
进程启动时持有唯一 TemporaryDirectory，并在导入 app 之前固定数据库/文件/配置输入。
唯一补丁是 ``DotEnvSettingsSource.__init__``：把 ``env_file`` 强制改为 ``None``，
再调用保存的原构造器——因此不会读取任何 dotenv 文件，也不触碰 BaseSettings、
reader 或前端构建产物。
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
PROJECT_DIR = BACKEND_DIR.parent

_DB_FILE_SUFFIXES = ("", "-wal", "-shm", "-journal")
_OWNER_PREFIX = "b01-tests-"

# 进程级状态（pytest 一次运行只引导一次）。
# 每项只在真正获取/安装之后才赋值：teardown 依据“已获取”而不是“已成功”。
_root: tempfile.TemporaryDirectory | None = None
_root_name: str | None = None  # 记录由本进程持有的具体根，teardown 后据此复核已删除
_paths: dict[str, Path] = {}
_env_before: dict[str, str] | None = None
_sys_path_before: list[str] | None = None
_cwd_before: str | None = None
_constructor_before = None
_constructor_installed = None
_sessions: list = []
_clients: list = []
_bootstrapped = False
_db_imported = False  # 本进程是否已成功导入 app.core.db（引擎因此拥有连接池资源）


def _app_modules() -> list[str]:
    return sorted(name for name in sys.modules if name == "app" or name.startswith("app."))


def _sqlite_path(url: str) -> Path:
    if not url.startswith("sqlite:///"):
        raise RuntimeError(f"测试数据库必须是 sqlite 文件，实际为 {url!r}")
    return Path(url[len("sqlite:///"):]).resolve()


def _refuse_preloaded() -> None:
    preloaded = _app_modules()
    if preloaded:
        shown = ", ".join(preloaded[:5]) + (" …" if len(preloaded) > 5 else "")
        raise RuntimeError(
            f"当前解释器已导入 app 包（{shown}）。"
            "本测试底座不认领、不连接、不清理已加载应用的数据库或文件；"
            "请在新 Python 进程中运行 pytest（同一进程重复 pytest.main 会被拒绝）。"
        )


def _restore_process_state() -> None:
    """只还原“与本进程获得时不同”的部分，避免无谓副作用。"""
    global _constructor_installed
    if _constructor_installed is not None:
        from pydantic_settings.sources.providers.dotenv import DotEnvSettingsSource

        if DotEnvSettingsSource.__dict__.get("__init__") is _constructor_installed:
            DotEnvSettingsSource.__init__ = _constructor_before
        _constructor_installed = None
    if _sys_path_before is not None and sys.path != _sys_path_before:
        sys.path[:] = _sys_path_before
    if _cwd_before is not None and os.getcwd() != _cwd_before:
        os.chdir(_cwd_before)
    if _env_before is not None and dict(os.environ) != _env_before:
        os.environ.clear()
        os.environ.update(_env_before)


def _bootstrap() -> None:
    """导入 app 之前：拒绝预加载、固定输入、安放唯一补丁、持有临时根。"""
    global _root, _env_before, _sys_path_before, _cwd_before, _bootstrapped
    global _constructor_before, _constructor_installed, _root_name
    global _db_imported

    _refuse_preloaded()

    from pydantic_settings.sources.providers.dotenv import DotEnvSettingsSource

    original_init = DotEnvSettingsSource.__init__

    _env_before = dict(os.environ)
    _sys_path_before = list(sys.path)
    _cwd_before = os.getcwd()
    _root = tempfile.TemporaryDirectory(prefix=_OWNER_PREFIX)
    _root_name = Path(_root.name).name
    base = Path(_root.name).resolve()

    _paths.update(
        db=base / "db" / "main.db",
        files=base / "files",
        frontend=base / "missing-frontend-dist",
        marker=base / "bootstrap.marker",
    )
    _paths["db"].parent.mkdir(parents=True, exist_ok=True)
    _paths["files"].mkdir(parents=True, exist_ok=True)
    _paths["marker"].write_bytes(b"b01-bootstrap-owner\n")

    os.environ.update(
        DATABASE_URL=f"sqlite:///{_paths['db'].as_posix()}",
        FILE_STORAGE_ROOT=str(_paths["files"]),
        DEMO_MODE="false",
        MODEL_PROVIDER="mock",
        FRONTEND_DIST=str(_paths["frontend"]),
        ALLOWED_ORIGINS="http://127.0.0.1:8000",
    )
    if BACKEND_DIR.as_posix() not in sys.path:
        sys.path.insert(0, BACKEND_DIR.as_posix())

    def free_of_dotenv(self, settings_cls, *args, **kwargs):  # noqa: ANN001
        # 安装版本 2.16.2 的签名：(self, settings_cls, env_file=..., ...)。
        # env_file 只可能占据第一个可选位置参数；两种传法都归一为“关键字 None”，
        # 且不再保留位置槽位，避免 got multiple values for argument 'env_file'。
        kwargs.pop("env_file", None)
        if args:
            args = args[1:]
        kwargs["env_file"] = None
        return original_init(self, settings_cls, *args, **kwargs)

    _constructor_before = original_init
    _constructor_installed = free_of_dotenv
    DotEnvSettingsSource.__init__ = free_of_dotenv

    # 真实源码路径检查：配置与引擎都来自实际 app 源码。
    import app.core.config as app_config

    source = Path(app_config.__file__).resolve()
    if source != (BACKEND_DIR / "app" / "core" / "config.py").resolve():
        raise RuntimeError(f"加载的配置源码不在项目后端目录: {source}")

    # 引擎在这里才真正创建连接池；只有成功导入后才能由 teardown dispose。
    from app.core.db import engine  # noqa: F401

    _db_imported = True
    from app import main as app_main
    app_main.app = app_main.create_app(startup_context={'port': 8000, 'testing': True, 'allow_create': True, 'demo': False})
    _bootstrapped = True


def _close_resources() -> None:
    """关闭本测试的客户端/session，再 dispose 引擎。"""
    from app.core.db import engine

    while _clients:
        _clients.pop().close()
    while _sessions:
        _sessions.pop().close()
    engine.dispose()


def _delete_database_files() -> None:
    for suffix in _DB_FILE_SUFFIXES:
        candidate = Path(f"{_paths['db']}{suffix}")
        if candidate.is_file():
            candidate.unlink()


def _reset_files() -> None:
    """只处理本次 root：删确切库文件、清空私有文件目录内容。"""
    from app.core.config import get_settings

    _delete_database_files()
    files = _paths["files"]
    for entry in files.iterdir():
        if entry.is_dir():
            shutil.rmtree(entry)
        else:
            entry.unlink()
    get_settings.cache_clear()


def _teardown_process() -> None:
    """pytest 结束（含 bootstrap 中途异常）：恢复已获取的进程状态并精确删除本次 root。

    bootstrap 中途失败时 ``_bootstrapped`` 为 False，但补丁、环境变量、sys.path 或临时根
    可能已经安装/产生；因此这里只按“实际已获取”逐项恢复，任一步失败都继续后面步骤。
    """
    global _root, _bootstrapped, _root_name, _constructor_before, _constructor_installed
    global _db_imported

    owned_root, owned_name = _root, _root_name
    db_imported, _db_imported = _db_imported, False
    failures: list[BaseException] = []
    if db_imported:
        # 只有本底座真正创建过引擎才关闭/释放。半导入的 app 模块、或调用方预加载的
        # 外来应用（已被 _refuse_preloaded 拒绝）都不在这里重新导入或处置。
        try:
            from app.core.db import engine

            _close_resources()
            engine.dispose()
        except BaseException as exc:  # noqa: BLE001 - 逐项恢复，最后统一抛出
            failures.append(exc)
    try:
        _restore_process_state()
    except BaseException as exc:  # noqa: BLE001
        failures.append(exc)
    finally:
        _root = None
        _root_name = None
        _bootstrapped = False
        _constructor_before = None
        _constructor_installed = None
        if owned_root is not None:
            try:
                owned_root.cleanup()
            except BaseException as exc:  # noqa: BLE001
                failures.append(exc)
            if owned_name is not None and (Path(tempfile.gettempdir()) / owned_name).exists():
                failures.append(RuntimeError(f"临时根未能删除: {owned_name}"))
    if failures:
        raise RuntimeError("B01 进程状态恢复不完全") from failures[0]


def pytest_configure(config: pytest.Config) -> None:
    try:
        _bootstrap()
    except BaseException:
        _teardown_process()
        raise


def pytest_unconfigure(config: pytest.Config) -> None:
    # 兜底：只清理本次 pytest 仍未释放的资源，不重复报告。
    _teardown_process()


# ---------------------------------------------------------------------------
# fixtures：调用方直接请求 db_session / client；没有额外的 factory fixture。
# ---------------------------------------------------------------------------
@pytest.fixture
def b01_root() -> Path:
    return Path(_root.name).resolve()


@pytest.fixture
def b01_db_path() -> Path:
    return _paths["db"]


@pytest.fixture
def b01_private_paths() -> dict[str, Path]:
    return dict(_paths)


@pytest.fixture
def b01_files_dir() -> Path:
    return _paths["files"]


@pytest.fixture
def b01_marker_path() -> Path:
    return _paths["marker"]


@pytest.fixture
def b01_original_constructor():
    return _constructor_before


@pytest.fixture
def db_session():
    from app.core.db import SessionLocal

    session = SessionLocal()
    _sessions.append(session)
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def client():
    from fastapi.testclient import TestClient

    from app.main import app
    with TestClient(app, base_url='http://127.0.0.1:8000', headers={'Origin': 'http://127.0.0.1:8000'}) as test_client:
        _clients.append(test_client)
        yield test_client
    test_client.close()


def owner_session(client):
    """Test-only launcher: exercise the real ticket exchange and bind request context."""
    from app.core.db import SessionLocal
    from app.auth.workspace import verify_binding
    with SessionLocal() as db:
        owner = verify_binding(db, client.app.state.binding)
        generation = owner.workspace_generation
    ticket = client.app.state.tickets.issue(client.app.state.binding.workspace_id, generation)
    response = client.post('/api/v1/system/session', json={'ticket': ticket})
    assert response.status_code == 200, response.text
    body = response.json()
    client.headers.update({'X-CSRF-Token': body['csrf_token'], 'X-Workspace-Id': body['workspace_id'],
                           'X-Workspace-Generation': str(body['generation'])})
    return body


@pytest.fixture
def owner_headers(client):
    body = owner_session(client)
    return {'X-CSRF-Token': body['csrf_token'], 'X-Workspace-Id': body['workspace_id'],
            'X-Workspace-Generation': str(body['generation'])}


@pytest.fixture
def demo_client():
    from fastapi.testclient import TestClient
    from app.main import create_app
    app = create_app(startup_context={'port': 8001, 'testing': True, 'allow_create': True, 'demo': True})
    with TestClient(app, base_url='http://127.0.0.1:8001', headers={'Origin': 'http://127.0.0.1:8001'}) as test_client:
        _clients.append(test_client)
        yield test_client


@pytest.fixture(autouse=True)
def reset_local_request_quotas():
    from app.system.routes import ticket_limiter
    ticket_limiter.reset()


@pytest.fixture(autouse=True)
def b01_fresh_database() -> None:
    """普通 setup：先关闭前测资源、删本 root 的库文件、init_db，本测试从空库开始。

    teardown 只关闭/dispose，不删库：本次测试提交的数据在测试内对独立连接可见，
    也确实落盘（生产语义）；下一个测试的 setup 才重建空库。这是刻意设计，不是泄漏。
    """
    _close_resources()
    _reset_files()

    from app.core.db import init_db

    init_db()
    yield
    _close_resources()


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    # 在返回前完成恢复与删除。若恢复不完整又无法把 rc 改成失败，直接抛出，
    # 让 pytest 以 INTERNALERROR（rc=3）结束，绝不静默返回“成功”。
    try:
        _teardown_process()
    except BaseException as exc:
        if exitstatus == 0:
            raise
        raise pytest.UsageError(f"B01 进程状态恢复不完全: {exc}") from exc
