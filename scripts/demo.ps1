<#
.SYNOPSIS
  One-command local demonstration: start the stack, run the scenarios, write an
  evidence bundle, remove the containers and the synthetic data volume.
.DESCRIPTION
  Prerequisites: Docker or Podman with a compose provider, and uv.
  Exit codes: 0 all scenarios passed, 1 a scenario failed, 2 setup failed.
.PARAMETER KeepStack
  Leave the stack running afterwards.
.PARAMETER Compose
  Compose command to use, for example "podman compose" or "uvx podman-compose".
#>
param(
    [switch]$KeepStack,
    [string]$Compose
)

$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)

function Test-Tool([string]$Name) { [bool](Get-Command $Name -ErrorAction SilentlyContinue) }

$engine = if (Test-Tool "docker") { "docker" } elseif (Test-Tool "podman") { "podman" } else { $null }
if (-not $engine) { Write-Error "Neither docker nor podman was found."; exit 2 }
if (-not $Compose) { $Compose = "$engine compose" }
$composeParts = $Compose -split " "
$composeExe = $composeParts[0]
$composeArgs = @($composeParts | Select-Object -Skip 1)

uv run python scripts/bootstrap_env.py
if ($LASTEXITCODE -ne 0) { exit 2 }
& $composeExe @composeArgs up --build -d
if ($LASTEXITCODE -ne 0) { exit 2 }

# Stop then start rather than restart: Podman refuses to restart a container
# whose one-shot migration dependencies have exited.
uv run python scripts/demo.py --restart-cmd "$Compose stop worker api && $Compose start worker api"
$status = $LASTEXITCODE

if (-not $KeepStack) { & $composeExe @composeArgs down -v }
exit $status
