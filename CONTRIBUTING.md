# Contributing

Thank you for helping improve the campus learning platform. Keep changes focused and preserve the local-first workspace and privacy boundaries. Do not include real student data, credentials, private exports, workspace databases, or unlicensed media in issues or patches.

## Development

- Backend: create a Python 3.11+ environment, install backend/requirements.txt, then run checks from backend/.
- Frontend: use Node.js 22 LTS (22.12+) or 24 LTS and run npm ci from frontend/. The pinned Vitest 5 requires these newer Node versions.
- Do not add a runtime or development dependency without documenting why it is needed and updating the corresponding manifest and lock file.
- Do not rewrite frozen migrations. Add a new migration and migration tests for schema changes.
- For A2 changes, update the frozen snapshot deliberately, recalculate its SHA-256 using the runner's canonical format, and document the new split; never tune thresholds against the frozen test set.

## Checks

Run the full backend pytest suite, then the frontend type check, tests, and production build:

    cd backend && python -m pytest -q
    cd ../frontend && npm run typecheck && npm test && npm run build

The suite includes migration and mounted-route inventory checks. Do not describe unrun checks as passing.

## Pull requests

Explain the user-visible or maintenance problem, the behavior changed, and the checks you ran. Call out changes to data handling, external network use, migrations, licensing, or supported deployment assumptions. Keep generated reports reproducible and omit local-only artifacts.
