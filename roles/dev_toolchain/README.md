# dev_toolchain

Full development toolchain for an Ubuntu 24.04 x86_64 dev VM with /dev/kvm.
Applied via `playbooks/juju-vm.yml` (not imported from `site.yml`).

## What it installs

| Area | Source | Notes |
|---|---|---|
| build-essential, clang, cmake, ninja, pkg-config, gdb | apt | |
| git, gh | apt (universe) | |
| python3 + pip + venv, pipx | apt | |
| uv | astral installer → /usr/local/bin | `creates` guard |
| Node LTS (26) + npm, pnpm | NodeSource apt + npm global | Node updates with apt; no corepack since Node 25 |
| Go 1.27.5 | go.dev tarball, sha256-pinned | bump pin in defaults |
| Rust stable + clippy/rustfmt | rustup, per-user, minimal profile | |
| JDK 17 + 21 | apt | 21 default; JAVA17_HOME/JAVA21_HOME exported |
| Android SDK | cmdline-tools zip (sha256-pinned) + sdkmanager | /opt/android-sdk; platform-tools, emulator, platforms;android-35, build-tools;35.0.0, google_apis x86_64 image, AVD `muse_api35` |
| Chrome stable | official .deb | avoids Ubuntu chromium snap; self-registers apt repo |
| Docker | apt docker.io + compose v2 + buildx | service enabled; user in docker/kvm/plugdev |
| jq, ripgrep, fd, bat, tmux, neovim | apt | fd/bat symlinked from fdfind/batcat |

Tailscale is assumed already present (not managed here).
Environment: `/etc/profile.d/dev-toolchain.sh` (ANDROID_HOME, JAVA_HOME, PATH).

## Disk budget (80 GB SSD)

Estimated installed footprint ~10–13 GB: apt toolchain + both JDKs ~3.5 GB,
Chrome ~0.4 GB, Docker ~0.6 GB (before images), Go ~0.3 GB, Rust ~1.2 GB,
Node ~0.2 GB, Android SDK + emulator + one system image ~4–6 GB,
AVD userdata grows with use (cap by wiping AVD). Leaves >60 GB headroom.
Verify script prints `df -h /` and per-tree `du`.

## Verify

On the VM after applying (new login shell so group membership applies):

    verify-toolchain --emulator --docker

Versions for every tool, hello builds (C via CMake/Ninja + clang, Go,
Rust/cargo, Java 17 and 21, Node, Python venv + uv), /dev/kvm check,
headless emulator boot waiting on `sys.boot_completed`, screenshot to
`~/emulator-boot.png`, log at `~/emulator.log`.

## Idempotence

apt `state: present`; Go/uv/rustup/Chrome/Android bootstrap guarded by
version or existence checks; sdkmanager only runs when a component
directory is missing; AVD creation guarded by its config.ini. A second
run should show no changes beyond apt cache refresh.
