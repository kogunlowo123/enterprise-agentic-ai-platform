# ADR 0008: Repository layout deviations from the original plan

Status: Accepted

## Context

The execution plan for this repository sketched a layout in which each
deployable under `apps/` had a top-level Python package named `app`, each
application and package had its own `pyproject.toml`, configuration was read
inside each application, and `deployment/` held both Kubernetes manifests and
a Helm chart. Four of those points were changed during implementation. This
record states what was changed and why, so that a reader comparing the plan
with the tree finds the differences explained in one place.

## Decision

### 1. Distinct package names instead of three packages named `app`

| Directory | Import package |
|---|---|
| `apps/api/` | `api_service` |
| `apps/worker/` | `worker_service` |
| `apps/mcp-server/` | `mcp_tool_server` |

All three applications are importable in one interpreter: the test suite
builds the API, a worker consumer and the tool server in the same process, and
one container image runs any of the three by command. Three packages named
`app` cannot coexist on one import path, and mypy and pytest would both
resolve the name ambiguously.

### 2. One root `pyproject.toml` and one `uv.lock`

The repository is a single non-packaged uv project (`[tool.uv] package =
false`). Source roots are put on the import path explicitly:

- pytest: `pythonpath = [".", "packages", "apps/api", "apps/worker", "apps/mcp-server"]`
- container image: `PYTHONPATH=/app:/app/packages:/app/apps/api:/app/apps/worker:/app/apps/mcp-server`

One lock file means every service runs the same dependency versions, one
`uv sync --frozen` builds the image, and there is a single file to audit.

### 3. A `platform_config` package

Settings shared by the API and the worker are one pydantic-settings class in
[`packages/platform_config`](../../packages/platform_config/__init__.py), read
from `EAIP_*` environment variables. Secrets have no defaults, so a process
missing one fails at start-up. The tool server has its own smaller settings
class in
[`mcp_tool_server/config.py`](../../apps/mcp-server/mcp_tool_server/config.py)
so that it never loads, or needs, the platform's database URL or the caller
authentication secret.

### 4. No Helm chart, and no Kubernetes manifests yet

`deployment/compose/` contains the PostgreSQL initialisation script used by
`compose.yaml` and the resource-limits overlay. There is no
`deployment/kubernetes/` directory and no Helm chart. Both are **Planned**. A chart that had never been installed
on a cluster would be a scaffold presented as a capability; cluster
provisioning is outside the authorised scope, so there is nothing to install
it on.

## Alternatives considered

- **Keep three `app` packages and run each service's tests in its own
  process.** Loses the single-process integration tests that drive API, worker
  and tool server together, which are the most valuable tests in the suite.
- **A uv workspace with one package per directory.** Gives per-service
  dependency sets and installable packages. Rejected for now: editable
  packaging added build configuration without changing behaviour, and the
  services share almost all dependencies.
- **Environment variables read ad hoc in each module.** Rejected; no single
  place to see or validate configuration.
- **Commit untested Kubernetes manifests.** Rejected for the reason above.

## Consequences

- Imports are unambiguous (`from api_service...`, `from worker_service...`).
- The packages are not installable distributions. Anything that runs the code
  must set the import path as shown above; `python -m ...` from the repository
  root without it fails with `ModuleNotFoundError`.
- All services upgrade dependencies together. The tool server image contains
  libraries only the platform uses (for example LangGraph), and the platform's
  source tree is present in the tool server's container because the image is
  shared.
- `Settings.tool_database_url` is declared in the platform settings but no
  platform code reads it. It is not set for the API or worker in
  `compose.yaml`.
- Documentation and scripts refer to `deployment/compose/` only.

## Risks

- A shared image weakens the separation between the tool server and the
  platform at the file-system level: the tool server container holds platform
  code (though not platform credentials).
- A path-based layout is easy to break by adding a source root in one place
  and not the others (pytest configuration, Dockerfile, mypy configuration).
- A reader who expects the directive's tree will look for
  `deployment/kubernetes/` and not find it. The architecture overview and this
  record both state that it is planned.

## Reconsider when

- The tool server is to be built, released or operated separately: split it
  into its own project and image.
- The contracts package is extracted
  ([ADR 0006](0006-in-repo-contracts-package.md)): move to a uv workspace with
  installable members.
- A cluster is available to test against: add manifests, then a chart, and
  change their status only after an install has been executed.

## Evidence

Status of the layout itself: **Implemented and tested** (the suite imports all
three applications in one process). Kubernetes manifests and Helm chart:
**Planned**.
