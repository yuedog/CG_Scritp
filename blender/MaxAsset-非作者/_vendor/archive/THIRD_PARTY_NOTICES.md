# Embedded archive backends

MaxAsset includes the following unmodified or minimally adapted third-party
components so users do not need to install or launch 7-Zip, WinRAR, UnRAR,
Homebrew packages, or Linux system packages.

## py7zr 1.1.3

- Project: https://github.com/miurahr/py7zr
- License: LGPL-2.1-or-later
- Use: in-process 7Z listing and extraction
- Local change: optional non-standard codec imports were made conditional.
  Standard 7Z LZMA/LZMA2, BCJ-through-liblzma, BZip2, Deflate, Copy, and Delta
  extraction remain in-process. MaxAsset rejects encrypted archives.

The complete bundled Python source and upstream license are present under
`common/py7zr` and `common/py7zr-1.1.3.dist-info/licenses`.

## multivolumefile 0.2.3

- Project: https://github.com/miurahr/multivolume
- License: LGPL-2.1-or-later
- Use: py7zr stream support

The complete bundled Python source and upstream license are present under
`common/multivolumefile` and `common/multivolumefile-0.2.3.dist-info`.

## rars 0.4.9

- Project: https://github.com/bitplane/rars
- Package metadata license expression: MIT OR Apache-2.0
- Use: in-process RAR2/RAR3/RAR5/RAR7 listing and extraction
- Windows x64 local change: the Python reader opens filesystem sources through
  the upstream path-backed API instead of first copying the entire archive
  into memory. It also exposes the upstream RAR5 buffered-decode limit so
  MaxAsset can size it from already validated members, with a 1 GiB safety cap.

The original wheel metadata, software-bill-of-materials file, and `COPYING`
file are retained alongside every Windows, Linux x86-64, Linux ARM64, and
macOS universal2 binary. MaxAsset selects only the binary matching the running
Blender platform.

## 7-Zip 26.02 standalone console

- Project: https://www.7-zip.org/
- License: GNU LGPL, BSD 3-clause, and the unRAR restriction as detailed in
  each bundled `License.txt`
- Use: bounded-memory, disk-backed fallback for multi-gigabyte RAR5 filtered
  members which the in-process decoder cannot stream safely

The unmodified official Windows x86-64, Linux x86-64, Linux ARM64, and macOS
universal console binaries and their upstream license are retained under each
platform's `7zip` directory. MaxAsset selects only the running platform's
binary and verifies its SHA-256 immediately before launch. It is never located
through `PATH`, a shell, or a user environment override.
