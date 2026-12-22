{
  description = "TRCC Linux — Thermalright LCD/LED Control Center";

  inputs = {
    nixpkgs.url = "https://channels.nixos.org/nixpkgs-unstable/nixexprs.tar.xz";
    flake-utils.url = "github:numtide/flake-utils";
  };

  outputs = { self, nixpkgs, flake-utils }:
    flake-utils.lib.eachDefaultSystem (system:
      let
        pkgs = nixpkgs.legacyPackages.${system};
        python = pkgs.python3;
        captureLibraries = [
          pkgs.gst_all_1.gstreamer pkgs.gst_all_1.gst-plugins-base pkgs.pipewire
        ];
      in {
        packages.default = python.pkgs.buildPythonApplication rec {
          pname = "trcc-linux";
          version = (builtins.fromTOML (builtins.readFile ./pyproject.toml)).project.version;
          pyproject = true;

          src = ./.;

          build-system = [ python.pkgs.hatchling ];

          dependencies = with python.pkgs; [
            pyside6
            numpy
            psutil
            pyusb
            pyudev          # Linux hotplug (live attach/detach + coldplug) — #139
            hidapi          # HID output-report transport — some firmware ignores
                            # libusb bulk and only accepts HID reports (#228)
            click
            typer
            fastapi
            cryptography
            uvicorn
            python-multipart
            prompt-toolkit
            sounddevice
            certifi
            nvidia-ml-py    # NVIDIA GPU temp/usage/clock — always on for NixOS
                            # users (the reader self-guards on non-NVIDIA hosts;
                            # NixOS can't `pip install` the optional extra) — #207
            dbus-python     # suspend/resume from logind: panels are restored
            pygobject3      # after sleep.  Other distros borrow the system's
                            # copies; a Nix closure has only what is listed.
            gst-python      # GNOME/KDE Wayland screen capture (PipeWire)
          ];

          nativeBuildInputs = [ pkgs.makeWrapper ];

          # A Nix-wrapped script gets its libraries from a line patched into
          # the script, so the interpreter alone has none: a child Python
          # (`sys.executable -m trcc daemon` starting the App, the doctor's
          # REST API check) found neither trcc nor pydantic.  PYTHONPATH is
          # inherited, so those children see what this process sees.
          makeWrapperArgs = [
            "--prefix" "PYTHONPATH" ":"
            "${placeholder "out"}/${python.sitePackages}:${python.pkgs.makePythonPath dependencies}"
            # Wayland screen capture: PyGObject finds GStreamer's bindings,
            # and GStreamer its plugins (pipewiresrc among them), by these.
            "--prefix" "GI_TYPELIB_PATH" ":"
            "${pkgs.lib.makeSearchPathOutput "out" "lib/girepository-1.0" captureLibraries}"
            "--prefix" "GST_PLUGIN_SYSTEM_PATH_1_0" ":"
            "${pkgs.lib.makeSearchPathOutput "out" "lib/gstreamer-1.0" captureLibraries}"
          ];

          propagatedBuildInputs = [
            pkgs.portaudio
            pkgs.libusb1
            pkgs.p7zip
            pkgs.sg3_utils
            pkgs.ffmpeg
          ];

          # find_library finds nothing on NixOS (no ldconfig, gcc or ld), so
          # TRCC's core is handed each library's store path (#336) -- which
          # alone puts the library in the closure (propagating it would add
          # its -bin and -dev too).  --replace-fail stops this build if that
          # line is ever renamed.
          postPatch = ''
            # turbojpeg: JPEG panel frames.  portaudio: the doctor's line (it
            # said "no PortAudio library" while sounddevice played fine).
            # projectM-4: the Audio Visualizer add-on, which no build step
            # can reach -- it asks TRCC's core where the library is.
            substituteInPlace src/trcc/core/shared_libraries.py \
              --replace-fail 'PACKAGED: dict[str, str] = {}' \
                             'PACKAGED: dict[str, str] = {"turbojpeg": "${pkgs.lib.getLib pkgs.libjpeg_turbo}/lib/libturbojpeg.so.0", "portaudio": "${pkgs.lib.getLib pkgs.portaudio}/lib/libportaudio.so.2", "projectM-4": "${pkgs.lib.getLib pkgs.libprojectm}/lib/libprojectM-4.so.4"}'
            # A login entry or a systemd unit starts TRCC with no wrapper
            # around it, so they name the launcher, not `python -m trcc`.
            substituteInPlace src/trcc/adapters/system/_autostart.py \
              --replace-fail 'LAUNCHER: str | None = None' \
                             'LAUNCHER: str | None = "${placeholder "out"}/bin/trcc"'
          '';

          # Skip tests during build (they need USB devices)
          doCheck = false;

          postInstall = ''
            # udev rules
            install -Dm644 packaging/udev/70-trcc-lcd.rules \
              $out/lib/udev/rules.d/70-trcc-lcd.rules
            # A built-in module's devices: elsewhere it writes this rule when
            # switched on; NixOS builds /etc from the configuration, so the
            # package carries it (dev/gen_packaging_setup.py).
            install -Dm644 packaging/udev/70-trcc-module-rgb.rules \
              $out/lib/udev/rules.d/70-trcc-module-rgb.rules

            # modprobe config
            install -Dm644 packaging/modprobe/trcc-lcd.conf \
              $out/etc/modprobe.d/trcc-lcd.conf

            # modules-load
            install -Dm644 packaging/modprobe/trcc-sg.conf \
              $out/etc/modules-load.d/trcc-sg.conf
            install -Dm644 packaging/modprobe/trcc-rapl.conf \
              $out/etc/modules-load.d/trcc-rapl.conf

            # desktop entry
            install -Dm644 src/trcc/assets/trcc-linux.desktop \
              $out/share/applications/trcc-linux.desktop

            # polkit policy
            install -Dm644 src/trcc/assets/com.github.lexonight1.trcc.policy \
              $out/share/polkit-1/actions/com.github.lexonight1.trcc.policy

            # privileged helpers (pkexec targets): MCHBAR timings, DRAM slots,
            # RAM-lighting access
            install -Dm755 src/trcc/assets/trcc-imc $out/bin/trcc-imc
            install -Dm755 src/trcc/assets/trcc-dmi $out/bin/trcc-dmi
            install -Dm755 src/trcc/assets/trcc-ram-access $out/bin/trcc-ram-access
            install -Dm755 src/trcc/assets/trcc-ram-access-off $out/bin/trcc-ram-access-off
            install -Dm755 src/trcc/assets/trcc-module-devices $out/bin/trcc-module-devices
            install -Dm755 src/trcc/assets/trcc-module-devices-off $out/bin/trcc-module-devices-off
          '';

          meta = with pkgs.lib; {
            description = "Thermalright LCD/LED Control Center for Linux";
            homepage = "https://github.com/Lexonight1/thermalright-trcc-linux";
            license = licenses.gpl3Plus;
            platforms = platforms.linux;
            maintainers = [ ];
          };
        };

        # Dev shell for contributors
        devShells.default = pkgs.mkShell {
          packages = [
            (python.withPackages (ps: with ps; [
              pyside6 numpy psutil pyusb pyudev hidapi click typer fastapi cryptography uvicorn
              python-multipart prompt-toolkit sounddevice dbus-python pygobject3
              pytest pytest-cov pytest-xdist httpx nvidia-ml-py ruff
            ]))
            pkgs.portaudio
            pkgs.libusb1
            pkgs.p7zip
            pkgs.sg3_utils
            pkgs.ffmpeg
          ];
        };
      }
    ) // {
      # NixOS module for system-level integration
      nixosModules.default = { config, lib, pkgs, ... }:
        let
          cfg = config.programs.trcc-linux;
        in {
          options.programs.trcc-linux = {
            enable = lib.mkEnableOption "TRCC Linux — Thermalright LCD/LED Control Center";
            # Opt-in, as on every distro: the chipset SMBus also carries the
            # memory's own settings chips, and Linux grants a whole bus, so
            # every program the seat user runs could reach them.  /etc is
            # read-only here, so `trcc system ram-lighting enable` cannot
            # write this rule -- it is declared instead, and TRCC reads it.
            ramLighting = lib.mkEnableOption
              "RGB memory lighting: the user at the seat may open the chipset SMBus";
            # On by default, as `trcc setup` installs it on every other
            # distro; NixOS cannot run setup, so the unit is declared here.
            service = lib.mkOption {
              type = lib.types.bool;
              default = true;
              description = "Run the TRCC App as a user service from login, so the panels keep going through a logout into another session.";
            };
          };

          config = lib.mkIf cfg.enable (lib.mkMerge [ {
            environment.systemPackages = [ self.packages.${pkgs.stdenv.hostPlatform.system}.default ];

            # Both rule files tag uaccess, which 73-seat-late.rules applies --
            # extraRules land in 99-local.rules, too late, so each goes in as
            # its own 70- rule package.  The coolers' rule has its RAPL line's
            # `/bin/chmod` (fine on FHS distros) rewritten to the Nix store
            # path: NixOS has no `/bin/chmod`, and its udev-rules builder
            # rejects absolute-path programs that don't exist, failing the
            # whole system build (#207).
            services.udev.packages = [
              (pkgs.writeTextDir "lib/udev/rules.d/70-trcc-lcd.rules"
                (builtins.replaceStrings
                  [ "/bin/chmod" ] [ "${pkgs.coreutils}/bin/chmod" ]
                  (builtins.readFile ./packaging/udev/70-trcc-lcd.rules)))
              (pkgs.writeTextDir "lib/udev/rules.d/70-trcc-module-rgb.rules"
                (builtins.readFile ./packaging/udev/70-trcc-module-rgb.rules))
            ];

            # The coolers' rule gives them to the user at the seat and to this
            # group -- the App's user service after a logout, a headless box.
            # Join it with users.users.<name>.extraGroups = [ "trcc" ];
            users.groups.trcc = { };

            boot.kernelModules = [ "sg" ];

            boot.extraModprobeConfig = ''
              options usb-storage quirks=0402:3922:u,0416:5406:u,87cd:70db:u
            '';
          }
          (lib.mkIf cfg.service {
            # The unit `trcc setup` writes elsewhere (_SERVICE_TEMPLATE,
            # adapters/system/_autostart.py) -- tests/ gate the two agree.
            systemd.user.services.trccd = {
              description = "TRCC Linux -- the App that drives your panels";
              documentation = [ "https://github.com/Lexonight1/thermalright-trcc-linux" ];
              wantedBy = [ "default.target" ];
              environment.QT_QPA_PLATFORM = "offscreen";
              # A NixOS unit's PATH is a handful of core tools.  The App
              # looks tools up as a shell-started one does (pw-record, the
              # package manager, pkexec), so it gets the system's profile.
              path = [ "/run/wrappers" "/run/current-system/sw" ];
              serviceConfig = {
                Type = "simple";
                # The profile's link, as the App names itself here
                # (_stable_launcher): it recognises this unit as its own,
                # and a restart after an update runs the new version.
                ExecStart = "/run/current-system/sw/bin/trcc daemon";
                Restart = "on-failure";
                RestartSec = 5;
                RestartPreventExitStatus = 75;
              };
            };
          })
          (lib.mkIf cfg.ramLighting {
            # A 70- rule package, like the RGB rule: uaccess must land before
            # 73-seat-late.rules.  i2c-dev creates the bus's device file.
            services.udev.packages = [
              (pkgs.writeTextDir "lib/udev/rules.d/70-trcc-ram-lighting.rules"
                (builtins.readFile ./packaging/nixos/70-trcc-ram-lighting.rules))
            ];
            boot.kernelModules = [ "i2c-dev" ];
          }) ]);
        };
    };
}
