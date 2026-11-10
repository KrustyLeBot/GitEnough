#!/bin/sh
# Builds release/GitEnough-linux-x86_64 (single file). Run inside almalinux:9: its glibc 2.34 lets the binary
# run on any distribution with glibc 2.34 or newer (Ubuntu 22.04+, Debian 12+, Fedora 35+, RHEL 9+).
set -eu
cd "$(dirname "$0")/.."

# binutils for PyInstaller; the rest is what Qt's xcb plugin loads, bundled so a desktop lacking
# libxcb-cursor and friends still starts ("could not load the Qt platform plugin xcb").
dnf install -y -q epel-release
dnf install -y -q python3.12 python3.12-devel binutils libxkbcommon-x11 xcb-util-cursor xcb-util-image \
    xcb-util-keysyms xcb-util-renderutil xcb-util-wm fontconfig freetype libX11-xcb dbus-libs mesa-libEGL \
    mesa-libGL

PY=python3.12
$PY -m venv /tmp/venv
/tmp/venv/bin/pip install -q -r requirements.txt pyinstaller
/tmp/venv/bin/python -m PyInstaller --noconfirm --onefile --windowed --name GitEnough-linux-x86_64 \
    --hidden-import keyring.backends.SecretService \
    --exclude-module tkinter \
    --distpath dist-linux --workpath build-linux --specpath build-linux \
    main.py
mkdir -p release
cp dist-linux/GitEnough-linux-x86_64 release/GitEnough-linux-x86_64
chmod 755 release/GitEnough-linux-x86_64
$PY tools/write_version.py linux
