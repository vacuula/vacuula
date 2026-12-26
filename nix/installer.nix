{
  lib,
  fetchFromGitHub,
  python3Packages,
  qt6,
  copyDesktopItems,
  makeDesktopItem,
}:
python3Packages.buildPythonApplication (finalAttrs: {
  pname = "vacuula-installer";
  version = "1.1.3";

  # The upstream pyproject requires uv_build <0.13, which is older than the
  # uv-build packaged in nixpkgs. The project is pure Python, so install it
  # directly instead of running its PEP 517 backend.
  format = "other";

  src = fetchFromGitHub {
    owner = "vacuula";
    repo = "installer";
    tag = "v${finalAttrs.version}";
    hash = "sha256-D0oBvelj3Q2TTQ2FdNI3KiFJv4O6HZTUT4ZpAOlkWyo=";
  };

  nativeBuildInputs = [
    copyDesktopItems
    qt6.wrapQtAppsHook
  ];

  buildInputs = [
    qt6.qtbase
    qt6.qtsvg
    qt6.qtwayland
  ];

  dependencies = with python3Packages; [
    h2 # httpx[http2]
    httpx
    pyserial
    pyside6
    pyusb
    requests
    tzdata
    zeroconf
  ];

  # The upstream release workflow writes this file from the release tag; the
  # checked-in file only has the development placeholder.
  postPatch = ''
    cat > src/vacuula_installer/_build_version.py <<'EOF'
    APP_VERSION = "${finalAttrs.version}"
    EOF
  '';

  dontConfigure = true;
  dontBuild = true;

  # The app expects assets/ and locales/ next to the vacuula_installer package
  # directory, both in PyInstaller builds and in development checkouts.
  installPhase = ''
    runHook preInstall

    sitePackages="$out/${python3Packages.python.sitePackages}"
    mkdir -p "$sitePackages"
    cp -r src/vacuula_installer "$sitePackages/vacuula_installer"
    cp -r src/assets src/locales "$sitePackages/"

    install -Dm644 src/assets/logo.svg "$out/share/icons/hicolor/scalable/apps/vacuula-installer.svg"

    install -Dm644 /dev/stdin "$out/lib/udev/rules.d/60-vacuula-installer.rules" <<'EOF'
    # Neato robot vacuum access for pyusb/serial.
    SUBSYSTEM=="usb", ATTR{idVendor}=="2108", ATTR{idProduct}=="780c", TAG+="uaccess", GROUP="dialout", MODE="0660"
    SUBSYSTEM=="usb", ATTR{idVendor}=="1d6b", ATTR{idProduct}=="0100", TAG+="uaccess", GROUP="dialout", MODE="0660"
    SUBSYSTEM=="tty", ATTRS{idVendor}=="2108", ATTRS{idProduct}=="780c", TAG+="uaccess", GROUP="dialout", MODE="0660"
    EOF

    mkdir -p "$out/bin"
    cat > "$out/bin/vacuula-installer" <<EOF
    #!/usr/bin/env python3
    import sys

    from vacuula_installer import main

    sys.exit(main())
    EOF
    chmod +x "$out/bin/vacuula-installer"

    runHook postInstall
  '';

  desktopItems = [
    (makeDesktopItem {
      name = "VacuulaInstaller";
      desktopName = "Vacuula Installer";
      comment = "Install Vacuula on your Neato robot";
      exec = "vacuula-installer";
      icon = "vacuula-installer";
      terminal = false;
      categories = ["Utility"];
      startupWMClass = "VacuulaInstaller";
    })
  ];

  # buildPythonApplication generates the wrapper itself; forward the Qt
  # environment arguments collected by wrapQtAppsHook into it.
  dontWrapQtApps = true;
  preFixup = ''
    makeWrapperArgs+=("''${qtWrapperArgs[@]}")
  '';

  doCheck = false;
  dontCheckPythonMetadata = true;

  meta = {
    description = "Setup wizard for installing Vacuula on Neato robot vacuums";
    homepage = "https://github.com/vacuula/installer";
    license = lib.licenses.agpl3Only;
    mainProgram = "vacuula-installer";
    platforms = lib.platforms.linux;
  };
})
