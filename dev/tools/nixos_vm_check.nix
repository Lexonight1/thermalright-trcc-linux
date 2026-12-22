# A real NixOS, booted in a VM, with the flake's module switched on -- the one
# place the declared user service, the login entry, the doctor and a Wayland
# screen capture can be seen working on NixOS.  No USB device is passed in,
# so no panel is touched.
#
# Run from the repo root, in a nixos/nix container with /dev/kvm (about
# 20 minutes the first time, mostly downloads):
#
#   nix-instantiate --impure dev/tools/nixos_vm_check.nix > /tmp/check.drv
#   nix-store --realise --option system-features "kvm nixos-test" \
#       "$(cat /tmp/check.drv)" 2>&1 | grep TRCC-CHECK
#
# Two steps on purpose: evaluating NixOS takes over 1 GB, and the first
# command gives it back before the VM starts.  Every TRCC-CHECK line states
# what it saw; the build fails when a `succeed` or an assert does.
{ flake ? builtins.getFlake (toString ../..) }:
let
  pkgs = flake.inputs.nixpkgs.legacyPackages.x86_64-linux;
  # A frame through the real chain: portal -> PipeWire -> GStreamer -> TRCC.
  # Up to five portal sessions, because on this rig (sway on a headless
  # output, software rendering) the wlroots portal stalls in some sessions
  # after 0 or 1 buffers ("out of buffers" in its own log), whatever the
  # pipeline -- measured 2026-12-21 with six pipeline variants in two orders:
  # the stall followed the session, never the variant.  So a frame is
  # REPORTED, and only the session itself (granted, with a size) is asserted.
  captureFrames = pkgs.writeText "capture_frames.py" ''
    import time
    from trcc.adapters.screencast.pipewire import PipeWireScreenCast
    for session in range(1, 6):
        cast = PipeWireScreenCast()
        started = cast.start(timeout=30)
        print("SESSION", session, "started", started, "granted", cast.granted, flush=True)
        assert started and cast.granted is not None, (started, cast.granted)
        frames, last = 0, None
        for _ in range(60):
            frame = cast.grab_frame()
            if frame is not None and frame is not last:
                frames, last = frames + 1, frame
            time.sleep(0.1)
        cast.stop()
        if last is not None:
            width, height, pixels = last
            assert len(pixels) == width * height * 3, (width, height, len(pixels))
            print("FRAME-OK session", session, ":", frames, "frames in 6 s,", width, "x", height, flush=True)
            break
        print("NO-FRAME session", session, flush=True)
        time.sleep(2)
  '';
in
pkgs.testers.runNixOSTest {
  name = "trcc-nixos";
  nodes.machine = { ... }: {
    imports = [ flake.nixosModules.default ];
    programs.trcc-linux.enable = true;
    users.users.alice = { isNormalUser = true; uid = 1000; extraGroups = [ "trcc" ]; };
    virtualisation.memorySize = 1024;
    # A Wayland desktop with no screen: sway on a headless output, PipeWire,
    # and the wlroots portal told to share that output without asking.
    programs.sway.enable = true;
    services.pipewire.enable = true;
    xdg.portal = {
      enable = true;
      wlr.enable = true;
      wlr.settings.screencast = { chooser_type = "none"; output_name = "HEADLESS-1"; };
      config.common.default = [ "wlr" ];
    };
  };
  testScript = ''
    def alice(cmd):
        return machine.succeed(
            f"su - alice -c 'export XDG_RUNTIME_DIR=/run/user/1000; {cmd}' 2>&1").strip()

    def check(name, text):
        for line in text.splitlines() or [""]:
            print(f"TRCC-CHECK {name}: {line}")

    active = "su - alice -c 'XDG_RUNTIME_DIR=/run/user/1000 systemctl --user is-active trccd.service'"
    machine.wait_for_unit("multi-user.target")
    machine.succeed("loginctl enable-linger alice")
    machine.wait_for_unit("user@1000.service")

    # 1. The declared service starts the App with the user's manager.
    machine.wait_until_succeeds(active, timeout=180)
    check("service enabled", alice("systemctl --user is-enabled trccd.service"))
    check("service unit", alice("systemctl --user cat trccd.service | grep -E ^ExecStart"))
    check("launcher link", alice("readlink -f /run/current-system/sw/bin/trcc"))
    status = "su - alice -c 'XDG_RUNTIME_DIR=/run/user/1000 trcc daemon-status'"
    machine.wait_until_succeeds(status, timeout=120)    # active != answering yet
    check("app", alice("trcc daemon-status"))
    check("app sees the system profile", alice("grep -c \"no known package manager\" .trcc/trcc.log || true") + " warnings about no package manager")

    # 2. The doctor on a real NixOS.
    check("doctor", alice("trcc doctor | grep -E \"WARN|FAIL|udev-rules|device-group|power-events|api-stack|install-integrity|Result\" || true"))

    # 3. The login entry names the profile's link, which follows updates.
    alice("trcc system autostart enable")
    entry = alice("grep ^Exec= .config/autostart/trcc.desktop")
    check("login entry", entry)
    assert entry == "Exec=/run/current-system/sw/bin/trcc gui --resume", entry

    # 4. After `trcc kill`, the next UI starts the App through the service.
    alice("trcc kill")
    machine.wait_until_fails(active, timeout=60)
    check("after kill", alice("trcc status | tail -1"))
    machine.succeed(active)
    started = alice("grep -c \"through its service\" .trcc/trcc.log || true")
    check("started through the service (log lines)", started)
    assert int(started) >= 1, started

    # 5. A real Wayland screen capture: the portal grants a session, and
    #    (reported, see captureFrames) frames reach TRCC.
    session = "export XDG_RUNTIME_DIR=/run/user/1000 WAYLAND_DISPLAY=wayland-1 XDG_CURRENT_DESKTOP=sway"
    machine.succeed(
        f"su - alice -c '{session}; WLR_BACKENDS=headless WLR_RENDERER=pixman "
        "WLR_LIBINPUT_NO_DEVICES=1 LIBSEAT_BACKEND=noop sway >/tmp/sway.log 2>&1 &'")
    machine.wait_for_file("/run/user/1000/wayland-1", timeout=60)
    alice("systemctl --user set-environment WAYLAND_DISPLAY=wayland-1 XDG_CURRENT_DESKTOP=sway")
    # Something that keeps redrawing: a still screen sends a screen copy no frames.
    machine.succeed(
        f"su - alice -c '{session}; foot sh -c \"while :; do date; sleep 0.2; done\" >/tmp/foot.log 2>&1 &'")
    machine.sleep(3)
    # The launcher's own environment (libraries, typelibs, plugins), then its Python.
    capture = alice(
        f"{session}; launcher=$(readlink -f /run/current-system/sw/bin/trcc); "
        "head -n -1 $launcher > /tmp/trcc-env.sh; . /tmp/trcc-env.sh; "
        "python=$(head -1 $(dirname $launcher)/.trcc-wrapped | cut -c3- | cut -d\" \" -f1); "
        "$python ${captureFrames} 2>&1 | grep -E \"SESSION|FRAME|Error\" | tail -12")
    check("wayland capture", capture)
    assert "started True granted ((0, 0), (1280, 720))" in capture, capture
    assert "Error" not in capture, capture
  '';
}
