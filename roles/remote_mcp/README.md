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
Upgrade: bump remote_mcp_repo_commit, re-run. Pin is a full commit
SHA by design (immutable, exact artifact naming/rollback); a release
tag would be mutable unless protected and needs role changes to the
40-hex validation, so tags are not used.

Multi-instance: remote_mcp_instances list in group_vars (role default
is empty). Each instance: own user, tsnet hostname/tag, caller
allowlist (name-bearing caller tags come from vault variables, never
literals in this repo), config with vault token hash only, user unit,
restart on config/unit/binary change, is-active verified. Binary
built once from pinned commit (GOTOOLCHAIN=auto; version stamped via
ldflags).

Instance options (A2, DESIGN467): uid (omit to keep the account's
uid), hardening strict|dev (dev drops the sandbox options for a dev
VM where the VM itself is the sandbox: UMask=0022, KillMode=mixed),
disabled_tools, desktop_socket (forwarded at /desktop/ by
remote-mcp; written to config only when set, so older binaries that
reject unknown keys still start), environment (unit Environment=
lines), legacy_migration (default true; false skips the old
pi-muse-mcp stop/migrate/remove steps on fresh machines),
code_index/lsp (config blocks written only when set; LSP server
binaries themselves are not installed by this role),
remove_dropins (stale remote-mcp.service.d filenames deleted so a
manual ExecStart override cannot shadow the pinned binary).
