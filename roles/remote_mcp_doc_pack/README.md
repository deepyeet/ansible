# remote_mcp_doc_pack

Document worker for remote-mcp (U2.1b): rootless Docker image,
verified models, worker user unit, and the `document_pack`
config block. Three plays, run in order, `--check --diff` first:

1. `playbooks/doc-worker-01-host-prereqs.yml` (privileged, owner
   gate G-2): Docker CE apt repo (checksum-pinned key) solely for
   `docker-ce-rootless-extras` (the distro `docker.io` ships no
   rootless setup tool; extras version pinned to match the
   distro dockerd), `uidmap`, `slirp4netns`, `fuse-overlayfs`,
   `dbus-user-session`, subuid/subgid (existing ranges
   preserved), cgroup delegation drop-in (effective at next
   user-manager restart; cpu/memory/pids already delegated),
   linger. Then the `docker_rootless` role runs
   `dockerd-rootless-setuptool.sh install` and enables the user
   `docker.service`. No sudo, no docker group, rootful daemon
   untouched.
2. `playbooks/doc-worker-02-image.yml` (unprivileged): asserts
   the source tree is the pinned clean commit, fetches and
   verifies models into the docstore, builds the amd64 image in
   rootless Docker (`INCLUDE_GHOSTSCRIPT=0` by default), and
   records digest + previous digest (rollback) in
   `~/.local/share/remote-mcp/doc-worker-image.json`. Private
   local build: never pushed to a registry.
3. `playbooks/doc-worker-03-worker.yml` (unprivileged): installs
   the pinned `run_worker.py` launcher, the
   `remote-mcp-doc-worker` user unit (image by digest, rootless
   hardening flags enforced by the launcher), merges the
   `document_pack` block into the existing config (token hash
   preserved, never printed; one-time `.prev-docpack` backup),
   restarts remote-mcp on config change, then verifies
   `run_worker.py --check` and the socket smoke
   (hello/health/cancel/secret sentinel).

Rollout gate: the worker service runs socket-only before U2.7;
`doc_pack_enabled`/`deployment_profile`/access vars stay
`false`/`off`/`off` in group vars until that gate flips them.
`pi-muse2` is untouched (document access off there by design).

Vault: these plays need no vault variables. Running them from a
checkout whose `group_vars/all/vault.yml` cannot be decrypted
still requires a vault-less scratch copy of the repo (precedent
from the Dec 25 deploys) until the vault password path exists;
the plays themselves reference no secrets. Clean-machine
recreation additionally needs the source tree at the pinned
commit on the target (deploy-key clone is the remote_mcp role's
vault path, not duplicated here).

Rollback: `systemctl --user disable --now
remote-mcp-doc-worker`; restore `config.json.prev-docpack`;
`systemctl --user restart remote-mcp`. Image rollback digest is
in the state file. Host-prereq rollback is in
`tasks/prereqs.yml`.
