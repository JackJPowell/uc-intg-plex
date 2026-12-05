# Development

Use Python 3.14 and uv. From the repository root:

```shell
uv sync --locked
uv run --locked python intg-plex/driver.py
```

`pyproject.toml` declares dependencies; commit it with `uv.lock`. Add runtime libraries
with `uv add LIBRARY` and developer tools with `uv add --dev TOOL`. Do not maintain
separate requirements files. Use `uv lock --upgrade-package PACKAGE` for selective
updates, then test imports and behavior on Python 3.14.

The `test`, `lint`, and `typing` groups mirror uc-intg-demo and are included in `dev`,
which also retains the existing lint and format tools. Packaging tools stay in the
separate `build` group so normal development and production omit them.

# Code style and checks

Keep lines within 120 characters and use double quotes. Ruff, mypy, and pytest
settings live in `pyproject.toml`, adapted from uc-intg-demo to the Plex source tree.
The Python 3.11 analysis target matches the declared minimum supported version.

```shell
uv run --locked pytest
uv run --locked ruff check intg-plex tests
uv run --locked ruff format --check intg-plex tests
uv run --locked mypy
```

The existing tools remain available:

```shell
uv run --locked pylint intg-plex
uv run --locked flake8 intg-plex --max-line-length 120 --count --show-source --statistics
uv run --locked isort intg-plex --profile black --check --verbose
uv run --locked black intg-plex --check --verbose --line-length 120
```

For editor integration, select `.venv/bin/python`. Apply formatting only to files
being changed; adopting the tool defaults does not require reformatting the project.

# Development containers

```shell
docker compose -f dev/docker-compose.yml up --build
```

The Plex service watches Python and JSON files with nodemon. It runs
`/opt/venv/bin/python` explicitly, and `/opt/venv` remains available when source is
mounted at `/app`. Rebuild after dependency changes. When changing Python versions,
update `.python-version` and both Docker base images together.

See [release instructions](releasing.md) for native builds and acceptance checks.
