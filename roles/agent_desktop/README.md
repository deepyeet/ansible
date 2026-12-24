# agent_desktop

Agent-owned desktop on muse-vm (A3, DESIGN467): Xvfb on :90
(1600x1000, cookie auth, no TCP listener) + XFCE session +
deskgw desktop service on a 0600 unix socket
(%t/deskgw/desktop.sock), all as user muse with linger. The
deskgw release comes from the shared release_check/install/
activate tasks of the deskgw role (gateway role stays disabled
here). Restart only what changed: a deskgw-only change restarts
deskgw-desktop only, never agent-xserver, so GUI apps survive.

agent_desktop_server: xvnc swaps Xvfb for TigerVNC Xvnc (same
display/geometry/cookie) so the owner can watch/control over
VNC; bind stays loopback unless agent_desktop_vnc_bind is set
to the tailnet address. VNC password is generated on the VM
under %t/agent-xserver/passwd, never in this repo.

Helper: `deskgw --target vm` (SSH + curl --unix-socket) or
`--target vm --via https` (remote-mcp /desktop/ proxy).
agent-gui launches GUI apps on :90 detached. Android emulator
uses /dev/kvm (muse in kvm group, not sudo); drive it with adb
via exec_command.
