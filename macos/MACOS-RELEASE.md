<!-- SPDX-FileCopyrightText: Copyright 2026 D1 Reimagined contributors -->
<!-- SPDX-License-Identifier: GPL-2.0-or-later -->
# macOS release

The macOS zip is the normal (Windows) release with the Windows-only parts swapped for macOS ones. It is built from a published
release by `make-macos-release.sh`; nobody edits the zip by hand. It mirrors the [Linux release](../linux/LINUX-RELEASE.md).

## What is swapped

| Windows release | macOS zip |
|---|---|
| `Destiny.exe` (launcher) | `Play-macOS.command` (a Terminal menu around `macos/d1-mac.sh`) |
| `bin/pwsh/` | removed |
| `bin/shadPS4/shadPS4.exe` | `bin/macos/shadps4` plus its Vulkan files (`libvulkan*.dylib`, `*.json`), from `project-tiger-shadps4` (branch `d1`) |
| `bin/servers/*.exe` | `bin/macos/servers/*` (the same six servers, universal arm64 + x86_64) |
| (new) | `bin/macos/moltenvk/` (MoltenVK `libMoltenVK.dylib`, `MoltenVK_icd.json`, `LICENSE`, `VERSION.txt`): the Vulkan driver on Intel Macs |
| `macos/` | the current runner files (`d1-mac.sh`, `d1-profile.py`, `d1-self-to-elf.py`, `mission1.env`, `README.md`) |
| `SHA256SUMS.txt` | regenerated |

`RELEASE.txt` line 1 stays unchanged. `d1-mac.sh` detects the layout (`<root>/macos/`, `<root>/RELEASE.txt`, `<root>/bin/macos/`)
and then needs no `mac.env` for the source or the emulator: servers and emulator come from `bin/macos/`. A developer who wants
their own build sets `D1_USE_OWN=1`. The macOS emulator is an x86_64 program that runs through Rosetta 2 (the fork's `macos-sdl` job
builds it with `-DCMAKE_OSX_ARCHITECTURES=x86_64`); the servers are universal binaries (arm64 + x86_64, joined with `lipo`).
The Qt launcher of the Linux zip is not shipped: it wraps
`d1-linux.sh`, so the Mac gets a Terminal menu around `d1-mac.sh` instead.

## Intel Macs

Experimental and untested on real hardware: CI only checks that the servers run on an Intel runner (`--help`) and that the files are
there. The emulator is the same x86_64 program as on Apple Silicon (Rosetta 2 there, native on Intel); it needs macOS 26 (its deployment
target), which only some Intel Macs can run. The KosmicKrisp driver in the emulator zip is for Apple GPUs, so on an Intel Mac `d1-mac.sh`
points the emulator at the bundled MoltenVK (`bin/macos/moltenvk/MoltenVK_icd.json`, library path relative) unless `D1_MAC_VK_ICD` is set.
Upstream shadPS4 does not support Intel Macs, so problems are expected.

MoltenVK (Apache-2.0, KhronosGroup) is fetched by the workflow from a pinned release asset, `MoltenVK-macos.tar` of `v1.4.2`, and its
SHA-256 (in the workflow) is checked before use. To move to a newer MoltenVK, change `MOLTENVK_VERSION` and `MOLTENVK_SHA256` together
(the release page lists the asset's digest; check it by downloading once).

## Dispatching the workflow

1. The emulator side first: run the fork's `build.yml` (job `macos-sdl`, manual runs only) on the release's emulator commit and publish
   the artifact's contents as `shadps4-d1-macos.zip` on the emulator release `d1-<sha7>` (beside `shadps4-d1-linux-appimage.zip`).
   The zip holds `shadps4`, `libvulkan.dylib`, `libvulkan_kosmickrisp.dylib` and `kosmickrisp_mesa_icd.json` (at its root or in one folder).
2. Actions > macos-release > Run workflow:
   - `release_tag`: the source release whose Windows zip is the base, e.g. `v0.1.12`
   - `emulator_repo`: `p3n1cillin/project-tiger-shadps4`
   - `emulator_tag`: empty (`d1-<sha7>` of the base's emulator commit, else `d1-latest` while it is still that commit), or an explicit tag
   - `upload`: true to attach `ProjectTiger-macos-<version>.zip` and `SHA256SUMS-macos.txt` to the source release (only the last job can write)
3. The run fails if the emulator release is not of the commit the base's `RELEASE.txt` names.

Jobs: `macos-servers-build` (macos-26 for arm64 and macos-15-intel for x86_64, cargo, the six server crates), `macos-servers` (macos-26,
`lipo -create` into one universal binary per server; the artifact `macos-servers`), `macos-zip` (Linux, fetches the pinned MoltenVK,
assembles with `make-macos-release.sh` from the commit the run started on, so an older base still gets the current `macos/` files),
`macos-smoke` (macos-26 and macos-15-intel, unpacks the zip, checks checksums, architectures and `--help` of the servers), `attach`.

By hand: `macos/make-macos-release.sh --base ProjectTiger-tester-X.zip --servers <dir with the 6 universal servers> --moltenvk <dir with libMoltenVK.dylib and MoltenVK_icd.json> --emulator <unpacked emulator zip> --emulator-commit <fork commit> --out ProjectTiger-macos-X.zip`
(needs GNU `sort -z`, `zip` and `unzip`; `--allow-missing` builds a layout-only skeleton, never publish it).

## Known limits

Not proven on a Mac by CI: the game itself (CI cannot run the x86_64 emulator or Vulkan). Test by hand on one Apple Silicon Mac with a
legitimate dump before publishing (an Intel Mac, if one is at hand: it has never been run): setup, then hosted Orbit. The unsigned program needs `xattr -dr com.apple.quarantine <folder>`.
