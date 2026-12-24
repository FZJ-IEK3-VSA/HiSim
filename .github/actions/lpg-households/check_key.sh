#!/usr/bin/env bash
# Says whether a job must have the key of the pylpg service; see action.yml, mode check-key.
#
# HAS_KEY: 'true' if the secret is there. WITHOUT_SECRETS: 'true' for a pull request from a fork or from Dependabot.
# Writes pytest_args to $GITHUB_OUTPUT. The key itself is not among the script's inputs.
set -euo pipefail

if [ "${HAS_KEY}" = "true" ]; then
  echo "The key of the pylpg service is there."
  echo "pytest_args=--lpg-key-required" >> "$GITHUB_OUTPUT"
elif [ "${WITHOUT_SECRETS}" = "true" ]; then
  message="GitHub gives this pull request no secrets, as it comes from a fork or from Dependabot, so its jobs cannot ask the pylpg service for LoadProfileGenerator households. Tests that need one that is not cached are skipped and listed at the end of the log; a golden run that needs one fails."
  echo "::warning title=No key for the pylpg service::${message}"
  printf '### No key for the pylpg service\n\n%s\n' "${message}" >> "${GITHUB_STEP_SUMMARY:-/dev/null}"
  echo "pytest_args=" >> "$GITHUB_OUTPUT"
else
  echo "::error title=No key for the pylpg service::The repository secret RENOVISOR_LPG_KEY is missing or empty. Without it CI cannot get LoadProfileGenerator households from the backend's pylpg service (system_docs/testing.md)."
  exit 1
fi
