# remote_mcp_doc_pack

Document worker for remote-mcp: rootless Docker image, verified
models, worker user unit, and the `document_pack` config block.
Three plays, run in order, `--check --diff` first.

Privilege model (exact wording, U2.7): the inventory connects to
the VM as root over Tailscale SSH, so every play runs with a root
connection. That is the operator's existing access path, not a
privilege granted to the service account: `muse` has no sudo and
is not in any docker group, before or after these plays. Play 01
is privileged host setup (packages, subuid/subgid, cgroup
delegation, linger). Plays 02 and 03 do their work as `muse`
(`become_user`) so the image, docstore, unit, and config are
owned by the unprivileged service account; root only places
files with explicit owner/mode.

1. `playbooks/doc-worker-01-host-prereqs.yml` (privileged host
   setup, owner gate G-2): Docker CE apt repo (checksum-pinned
   key) solely for `docker-ce-rootless-extras` (the distro
   `docker.io` ships no rootless setup tool; extras version
   pinned to match the distro dockerd), `uidmap`,
   `slirp4netns`, `fuse-overlayfs`, `dbus-user-session`,
   subuid/subgid (existing ranges preserved), cgroup delegation
   drop-in (effective at next user-manager restart;
   cpu/memory/pids already delegated), linger. Then the
   `docker_rootless` role runs
   `dockerd-rootless-setuptool.sh install` and enables the user
   `docker.service`. The rootful daemon is untouched.
2. `playbooks/doc-worker-02-image.yml` (work as `muse`): asserts
   the source tree is the pinned clean commit, fetches and
   verifies models into the docstore, builds the amd64 image in
   rootless Docker (`INCLUDE_GHOSTSCRIPT=0` by default), and
   records digest + previous digest (rollback) in
   `~/.local/share/remote-mcp/doc-worker-image.json`. Private
   local build: never pushed to a registry. Idempotent: when
   the state file already records the pinned source commit and
   ghostscript flag and that digest exists in rootless Docker,
   the build is skipped (rebuilding would churn the digest on
   build timestamps) and the run reports no change.
3. `playbooks/doc-worker-03-worker.yml` (work as `muse`):
   installs the pinned `run_worker.py` launcher, the
   `remote-mcp-doc-worker` user unit (image by digest, rootless
   hardening flags enforced by the launcher), merges the
   `document_pack` block into the existing config (token hash
   preserved, never printed; one-time `.prev-docpack` backup),
   restarts remote-mcp on config change, then verifies
   `run_worker.py --check` and the socket smoke
   (hello/health/cancel/secret sentinel).

Rollout gate: role defaults keep document access
`false`/`off`/`off`. The VM group vars flip them to
`true`/`vm-doc` with default and loopback access `off` and one
`principal_access` rule granting `full` to the operator's MCP
node (U2.7 live rollout). Every other principal, and the second
Pi instance, stays off (fail-closed default).

Vault and clean-machine evidence (no secrets in this repo):
these plays reference no vault variables. Ansible still
auto-loads `group_vars/all/vault.yml`, so running from a
checkout without the vault password requires a vault-less
scratch copy (same tree minus `group_vars/*/vault.yml`, with
`vault_password_file` unset) — that is how the U2.1b and U2.7
runs were executed; it changes no task behavior because no
task reads a vault variable. A clean machine additionally
needs, outside these plays: the source tree at the pinned
commit on the target (deploy-key clone is the remote_mcp
role's vault path, not duplicated here), network access for
apt, the Docker base image, and model fetch (all
hash-verified), and the remote-mcp binary + config from the
remote_mcp role (vault token hash). Recreation evidence:
U2.1b ran all three plays live with `--check --diff` first and
an idempotence re-run at changed=0; U2.7 re-ran plays 02/03
for the v1.0 image/config and verified idempotence again.
No bare-metal/snapshot clean-VM recreation has been performed;
that remains unproven and is not claimed.

Rollback:
- Image: set `doc_pack_rollback_digest` to the previous digest
  (recorded as `rollback_digest` in the state file) and re-run
  play 03; the unit re-pins to that digest and the smoke
  verifies it. Clear the variable and re-run play 03 to return
  to the recorded digest. The old image must still exist in
  rootless Docker (it does unless pruned).
- Whole pack: `systemctl --user disable --now
  remote-mcp-doc-worker`; restore `config.json.prev-docpack`
  over `config.json` (or set `doc_pack_enabled: false` /
  profile `off` in group vars and re-run play 03);
  `systemctl --user restart remote-mcp`. Host-prereq rollback
  is in `tasks/prereqs.yml`.
