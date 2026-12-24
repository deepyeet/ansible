# pi_muse_mcp
Clones pinned deepyeet/pi-muse-mcp via vault deploy key, builds on Pi,
installs /usr/local/bin/pi-muse-mcp, config (token hash only from vault),
user unit. Empty Pi + ansible + vault recreates except tsnet enrollment
state (one-time auth key, owner) and token itself (vault of client).
Upgrade: bump pi_muse_mcp_repo_commit, re-run.
