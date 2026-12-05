#!/usr/bin/env bash
set -euo pipefail

# Run CodeRabbit locally before committing/pushing direct-to-main changes.
# The key is read from the environment and is never printed or persisted here.

if ! command -v coderabbit >/dev/null 2>&1; then
  echo "CodeRabbit CLI is not installed. Install it from the official CodeRabbit documentation." >&2
  exit 127
fi

if [[ -z "${CODERABBIT_API_KEY:-}" ]]; then
  echo "CODERABBIT_API_KEY is required. Use an Agentic API key stored in your local secret manager." >&2
  exit 2
fi

coderabbit review --uncommitted --include-untracked --api-key "$CODERABBIT_API_KEY"
