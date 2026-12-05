# CodeRabbit integration

**Status:** Repository policy and local CLI entrypoint added. Live CodeRabbit account connection, repository installation, credentials and a completed review remain unverified.

## Why CodeRabbit is retained

Agency OS does not replace CodeRabbit with an in-house clone. CodeRabbit remains an optional specialist review service. Agency OS owns the engineering workflow, authorization, evidence, approvals and release decisions; CodeRabbit supplies an independent review signal.

CodeRabbit findings are advisory and untrusted until verified against the source diff, tests and runtime behavior. CodeRabbit cannot merge, approve protected Agency OS actions, alter permissions, or deploy.

## Direct-to-main workflow

The repository workflow preference is direct commits to `main`, not mandatory pull requests. CodeRabbit's GitHub App review flow is PR-oriented, so it will not automatically review a direct push to `main`.

For this workflow, run the CodeRabbit CLI against staged, unstaged and untracked local changes before committing:

```bash
brew install coderabbit
export CODERABBIT_API_KEY='(load from your secret manager; do not paste into shell history)'
bash scripts/coderabbit-review.sh
```

The CLI's headless mode requires an **Agentic API key** from an organization where the user has an assigned seat. Store it in a local secret manager or protected environment variable; do not put it in `.env.runtime`, source control, prompts or logs. The script never prints or persists the key.

If a PR workflow is used in the future, the root `.coderabbit.yaml` configures CodeRabbit's hosted review behavior and path-specific instructions. Automatic approvals are explicitly disabled. The configuration does not create a PR or change branch protection.

## Data and security gate

Before sending proprietary or client code to CodeRabbit, the founder must approve the vendor's applicable plan, DPA, data region, retention/caching settings, subprocessors, security documentation and repository permissions. Begin with public or synthetic repositories. Do not infer that a Trust Center listing or marketing statement proves suitability for every client contract or data class.

Use the narrowest repository installation scope and permissions that still permit the chosen review mode. Re-check permissions when the vendor requests upgrades. Keep confidential and regulated client code excluded until the client policy and contractual review explicitly permit the service.

## Review acceptance

1. A review must identify the exact repository and commit/diff it covered.
2. Findings must include severity, file/line, rationale and evidence when available.
3. Reproduce findings with deterministic tests or focused inspection before changing code.
4. A finding is not a release blocker solely because CodeRabbit says so; the OS policy and verified evidence determine disposition.
5. A clean CodeRabbit review does not replace CI, migration tests, security tests, founder approval or human engineering review.
6. Incomplete/failed CLI runs (non-zero exit) are not clean reviews.

## Official references

- [CodeRabbit headless CLI integration](https://docs.coderabbit.ai/cli/headless-cli-integration)
- [CodeRabbit CLI reference](https://docs.coderabbit.ai/cli/reference)
- [CodeRabbit repository configuration](https://docs.coderabbit.ai/configuration/example/python/django)
- [CodeRabbit Trust Center](https://trust.coderabbit.ai/)
- [CodeRabbit Data Processing Addendum](https://www.coderabbit.ai/legal/dpa)
