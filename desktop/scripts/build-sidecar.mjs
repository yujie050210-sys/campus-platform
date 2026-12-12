/**
 * 把 backend 打成 sidecar：PyInstaller --onedir，默认产物放 src-tauri/binaries/campus-api/。
 *
 * 为什么用 onedir 而不是 onefile：
 * - onefile 每次启动要把自己解压到临时目录，冷启动多 2~5 秒，杀软误报率也更高；
 * - onedir 的 exe 直接运行，Tauri 的 `resources` 会把整个目录一起分发，成本一样。
 *
 * 隔离构建（B01-03）：设置 SIDECAR_OUT_ROOT（可选 SIDECAR_BUILD_ROOT）即把所有输出
 * 放到显式目录，默认行为保持不变；脚本只会删除本次输出目录里自己拥有的
 * campus-api 与工作目录，不会碰 src-tauri/binaries 下别的产物。
 *
 * 迁移资源：后端启动走 Alembic 冻结基线。app/core/migrations.py 用
 * ``Path(__file__).resolve().parents[2] / "migrations"`` 定位脚本目录，打包后即
 * ``<_MEIPASS>/migrations``，因此把 backend/migrations（env.py、script.py.mako、
 * versions/*.py）作为数据复制到同路径，并显式列出 alembic 的动态导入模块。
 */
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, rmSync, statSync, writeFileSync, readdirSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const desktop = resolve(here, "..");
const repo = resolve(desktop, "..");
const backend = join(repo, "backend");
const migrations = join(backend, "migrations");
const frontendDist = join(repo, "frontend", "dist");
const python = process.env.PYTHON || join(repo, ".venv", "Scripts", "python.exe");

const outRoot = resolve(process.env.SIDECAR_OUT_ROOT || join(desktop, "src-tauri", "binaries"));
const buildRoot = resolve(process.env.SIDECAR_BUILD_ROOT || join(desktop, "build"));
const appDir = join(outRoot, "campus-api");

function fail(message) {
  console.error(`\n[sidecar] ${message}\n`);
  process.exit(1);
}

if (!existsSync(python)) {
  fail(`找不到 Python：${python}\n请先创建 .venv，或用 PYTHON 环境变量指定解释器。`);
}
if (!existsSync(frontendDist)) {
  fail(`找不到前端产物：${frontendDist}\n请先在 frontend 目录执行 npm run build。`);
}
if (!existsSync(join(migrations, "versions", "0001_baseline.py"))) {
  fail(`找不到冻结迁移资源：${migrations}\n打包会缺 Alembic 基线，拒绝产出不可启动的 sidecar。`);
}

console.log(`[sidecar] 输出目录 ${outRoot}`);
console.log(`[sidecar] 工作目录 ${buildRoot}`);
console.log("[sidecar] 清理旧产物…");
rmSync(appDir, { recursive: true, force: true });
rmSync(buildRoot, { recursive: true, force: true });
mkdirSync(outRoot, { recursive: true });
mkdirSync(buildRoot, { recursive: true });

const args = [
  "-m",
  "PyInstaller",
  "--noconfirm",
  "--clean",
  "--onedir",
  "--name",
  "campus-api",
  "--distpath",
  outRoot,
  "--workpath",
  join(buildRoot, "work"),
  "--specpath",
  buildRoot,
  // 让 entry.py 能 import app（backend 目录）
  "--paths",
  backend,
  // 前端产物一起打进去，后端启动后自己托管
  "--add-data",
  `${frontendDist};frontend/dist`,
  // 冻结 Alembic 脚本目录：打包后位于 <_MEIPASS>/migrations，与 migrations.py 的定位一致
  "--add-data",
  `${migrations};migrations`,
  // alembic 的运行时动态导入（模板与版本脚本由 ScriptDirectory 加载）
  "--hidden-import",
  "alembic",
  "--hidden-import",
  "alembic.config",
  "--hidden-import",
  "alembic.script",
  "--hidden-import",
  "alembic.runtime.migration",
  "--collect-submodules",
  "alembic",
  // uvicorn 的协议实现是运行时动态导入的，PyInstaller 静态分析看不到
  "--hidden-import",
  "uvicorn.logging",
  "--hidden-import",
  "uvicorn.loops.auto",
  "--hidden-import",
  "uvicorn.protocols.http.auto",
  "--hidden-import",
  "uvicorn.protocols.websockets.auto",
  "--hidden-import",
  "uvicorn.lifespan.on",
  "--hidden-import",
  "multipart",
  "--hidden-import",
  "multipart.multipart",
  "--hidden-import",
  "pypdf",
  "--hidden-import",
  "docx",
  "--exclude-module",
  "tkinter",
  "--exclude-module",
  "matplotlib",
  "--exclude-module",
  "pytest",
  join(desktop, "sidecar", "entry.py"),
];

console.log("[sidecar] 开始打包（首次约 1~2 分钟）…");
try {
  execFileSync(python, args, { stdio: "inherit", cwd: desktop });
} catch (error) {
  fail(`PyInstaller 执行失败：${error.message}\n若是缺少 PyInstaller，请执行："${python}" -m pip install pyinstaller`);
}

const exe = join(appDir, "campus-api.exe");
if (!existsSync(exe)) {
  fail(`打包结束但找不到 ${exe}，请检查 PyInstaller 输出。`);
}
// 资源随 onedir 放在 _internal/（新版 PyInstaller）或目录根；两者都接受。
const migrationsPacked = [join(appDir, "_internal", "migrations"), join(appDir, "migrations")].some(
  (dir) => existsSync(join(dir, "versions", "0001_baseline.py")) && existsSync(join(dir, "env.py")),
);
if (!migrationsPacked) {
  fail(`打包结束但产物里没有 Alembic 迁移资源（env.py / versions/0001_baseline.py）：${appDir}`);
}

const sizeMb = (statSync(exe).size / 1024 / 1024).toFixed(1);
const files = readdirSync(appDir).length;
console.log(`\n[sidecar] 完成：${exe}`);
console.log(`[sidecar] 体积 ${sizeMb} MB（exe 本体），目录内 ${files} 项`);

// 记录版本信息，便于排查“用户装的是哪一版”
writeFileSync(
  join(appDir, "build-info.json"),
  JSON.stringify({ builtAt: new Date().toISOString(), python, frontendDist, migrations }, null, 2),
  "utf8",
);

console.log("[sidecar] 下一步：npm run build（或 npm run dev 走开发模式）");
