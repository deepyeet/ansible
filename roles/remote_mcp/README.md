# remote_mcp
Renamed from pi-muse-mcp 2026-12-24: generic remote MCP, not Pi-specific.
Clones pinned deepyeet/remote-mcp via vault deploy key (public key comment
remote-mcp-deploy; key material unchanged by rename), builds on target,
installs /usr/local/bin/remote-mcp, config (token hash only from vault),
user unit remote-mcp.service. Source repo must provide ./cmd/remote-mcp.
Compat: /usr/local/bin/pi-muse-mcp symlink to new binary; first apply
migrates ~/.config/pi-muse-mcp and ~/.local/state/pi-muse-mcp to
remote-mcp dirs (preserves tsnet enrollment) and removes old unit.
Tailnet hostname/tag defaults stay pi-muse / tag:pi-muse: enrollment
identity, rename separately with ACL change if wanted.
Empty target + ansible + vault recreates except tsnet enrollment state
(one-time auth key, owner) and token itself (vault of client).
Upgrade: bump remote_mcp_repo_commit, re-run.
