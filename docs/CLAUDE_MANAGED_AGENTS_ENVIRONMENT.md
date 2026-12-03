# Claude Managed Agents restricted Environment provisioning

`scripts/provision_claude_environment.py` creates a cloud Environment with explicit limited networking. It is dry-run by default and requires `--apply` for a provider write.

The generated configuration always:
- uses `type: cloud` and `networking.type: limited`;
- sets explicit `allowed_hosts` (empty is valid and means no network destinations);
- disables package managers and MCP server egress;
- omits packages and does not permit wildcard hosts, local/private names, IP addresses, URL schemes or ports.

This is intentionally stricter than a general-purpose coding sandbox. Each allowed host is also reachable by sandbox code for arbitrary HTTP operations; do not add a host unless it is trusted and required. A domain allowed for native web search/fetch is also exposed to the sandbox, so use a dedicated public/synthetic research environment and the smallest possible host list.

Example manifest:

```json
{
  "schema_version": 1,
  "name": "Agency OS Synthetic Research",
  "description": "Restricted environment for synthetic/public research tasks.",
  "allowed_hosts": ["example.com", "docs.python.org"]
}
```

Dry run:

```bash
python -m scripts.provision_claude_environment \
  --manifest ./private/synthetic-research-environment.json \
  --key synthetic-research
```

Create:

```bash
ANTHROPIC_API_KEY=... python -m scripts.provision_claude_environment \
  --manifest ./private/synthetic-research-environment.json \
  --key synthetic-research \
  --apply
```

The private journal defaults to `~/.config/agency-os/claude-environments.json` and is atomically stored with mode 0600. A separate mode-0600 process lock serializes creates. An unchanged manifest is reported as unchanged only after a provider GET confirms the Environment is active and its exact restricted networking policy has not drifted. Ambiguous provider writes enter manual review and are not retried. The script deliberately does not update or delete environments: use a new key and create a new restricted environment for policy changes, review it, then explicitly move the OS configuration to the new ID. Existing sessions may retain prior sandbox limits until they end.

Managed Agents is beta and is not eligible for ZDR or HIPAA BAA. Use public/synthetic data only unless a separate approved runtime and data-handling review establishes eligibility.
