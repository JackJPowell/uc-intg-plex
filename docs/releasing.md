# Building and releasing

Keep the version in `driver.json` and `pyproject.toml` consistent and add notes under
`## vVERSION` in `CHANGELOG.md`. Run `./setup.sh` once to enable the pre-push version
check.

Like uc-intg-demo, `.github/workflows/build.yml` calls the shared
[uc-intg-build workflow](https://github.com/JackJPowell/uc-intg-build/blob/v1.0.1/.github/workflows/build.yml)
at `@v1.0.1`. The shared workflow supports ty; this project runs pytest, Ruff
lint/format, and ty before building
and validating the device archive, then publishes Docker images and a GitHub release
for an eligible release event. GitHub Actions permissions are scoped in the caller.

Push a matching `v*` tag to release. Manual runs match the demo: they build and
validate without publishing. There is no manual version/tag input. Local validation
must not publish images, create tags, or create releases.

Release notes come from the matching changelog section; the shared workflow falls
back to GitHub-generated notes if no matching section exists. The shared workflow publishes non-draft releases and automatically marks
hyphenated versions as prereleases.

# Plex packaging settings

The caller retains `--strip --collect-all zeroconf` and otherwise uses the same
shared defaults as uc-intg-demo:

- Repository name `uc-intg-plex` selects integration name `plex`.
- The conventional `intg-plex/driver.py` entry point is detected automatically.
- Archives are now named `uc-intg-plex-VERSION-aarch64.tar.gz`, following the shared
  default rather than the previous `uc-intg-plex_driver-...` convention.
- The driver ID remains `plex_driver`, and the container image remains
  `ghcr.io/${repository_owner}/uc-intg-plex`.

Python comes from `.python-version` and dependencies from the committed `uv.lock`.
The shared workflow installs build dependencies separately and owns the PyInstaller
onedir name and output paths. Artwork placeholders are embedded in Python source;
there are no extra resources or custom hooks to copy.

The installation archive contains `driver.json` and `bin/driver`, with PyInstaller
libraries and data under `bin/_internal/`. The installer checksum remains
`plex_driver.hash`, with `sha256  ` followed by the SHA-256 digest and archive basename.

# Native compatibility

The shared v1 workflow currently builds on `ubuntu-24.04-arm`, rather than the
previous local workflow's `ubuntu-22.04-arm`. The glibc ceiling remains **2.38**:
its ELF validator rejects native binaries requiring newer GLIBC symbols.
An Ubuntu 24.04 build host alone does not establish target compatibility. If its
interpreter or collected libraries exceed the ceiling, the shared build must be
corrected; do not relax the ceiling or bypass validation.

[PyInstaller does not bundle glibc](https://pyinstaller.org/en/stable/usage.html#making-gnu-linux-apps-forward-compatible).
Check the executable, Python library, and every bundled native library, and test the
result on a glibc 2.38 device. Neither an x86_64 smoke build nor ARM64 Docker builds
under QEMU replace native CI and physical-device validation.

# Docker and dependency updates

The shared Docker publisher retains `linux/amd64` and `linux/arm64`, the exact Git
tag, and `latest` for stable releases. Prereleases receive only the exact tag. The GitHub release waits for successful packaging and Docker
publication.

Both Dockerfiles use Python 3.14 and uv 0.13.10. Production installs runtime only;
development also installs `dev`. Packaging tools stay in `build`. Dependencies are
installed during image builds into `/opt/venv`, outside the `/app` source mount.
Startup, the shell entrypoint, and nodemon use `/opt/venv/bin/python` explicitly.

Remove persisted custom startup commands in existing deployments or change them to
`/opt/venv/bin/python -u intg-plex/driver.py`. Retain the existing `/config` volume
when recreating containers. Rebuild development images after dependency changes.
Update `.python-version` and both Docker base images together when changing Python.

`.github/dependabot.yml` checks GitHub Actions and reusable workflow references
weekly. Python dependency updates still use `uv add` or selective `uv lock` updates,
with both manifest and lockfile committed.

# Validation

Run the same checks locally before release:

```shell
uv lock --check
uv run --locked pytest
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked ty check
git diff --check
```

To preserve an existing environment, set `UV_PROJECT_ENVIRONMENT` to a temporary
path. Parse workflow and Dependabot YAML, run actionlint, and validate changed shell
scripts and Compose configuration. Build both Dockerfiles without pushing and check
imports, dependency groups, an older PATH, and the development source bind mount.

The migration checks passed locked runtime/dev/build installations, both Dockerfiles
on amd64 and emulated ARM64, imports, development reload, archive layout/permissions,
and installer checksums. A Bookworm x86_64 frozen smoke build started successfully
and its 127 ELF files met the glibc ceiling. The separate host-built smoke bundle
required GLIBC_2.42 and is unsuitable for release.

For the framework 1.12.5 lifecycle update, pytest passes 43 tests plus 17 subtests,
Ruff lint and formatting pass, and ty checks the integration source successfully.
Tests use controlled WebSocket and HTTP boundaries; no live Plex server was used.
See [device lifecycle](code_guidelines.md#device-lifecycle) for the contracts and resource ownership.
Hosted execution of workflow v1.0.1 and physical-device validation remain outstanding.
