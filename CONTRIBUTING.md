# Contributing to prag

Thanks for contributing. Please open an issue before starting substantial
work, so the intended direction is clear.

## Local checks

Run the same checks used by CI before opening a pull request:

```sh
cd backend && pip install -e ".[dev]" && ruff check . && mypy app && pytest
cd ../frontend && npm ci && npm run build
```

Do not commit `.env`, Telegram session files, proxy credentials, SQLite data,
or built/dependency directories. Use `.env.example` for new configuration.

Keep pull requests focused, add tests for behavior changes, and describe any
user-visible or deployment impact in the pull request.
