# iOS 26 on Galaxy S20 Ultra — source snapshot 0166

See the [Korean build and status notes](README.ko.md) for the complete procedure and limitations.

This directory preserves the **iOS 26** S20 Ultra SM-G988N/z3q port separately from the repository's original iOS 16 build. It contains a checksum manifest and complete changed/added source overlay against Apple open-source XNU `xnu-12377.121.6`, chronological patches 0152–0166, resident EFI loader source, HotMetal2/Turnip source, and diagnostic settings. iOS 27 experiments are excluded.

Firmware input: iPhone12,3/D421AP, iOS26.5.2 build23F84. Device-tested on2026-11-23: home screen and sec_ts touch; seven XNU cores (one physical core remains with the resident loader); A650 native GPU submissions through HotMetal2/metal2vulkan/Turnip. Patch 0166 separates renderer buffers from the live panel scanout; the user reported flicker gone or substantially reduced. Short active five-second windows measured 56.2/60.0/58.2fps, **not** sustained performance or 120Hz verification. Icons, glyph effects and wallpaper remain incomplete; long-run stability is unverified. Display output still uses CPU copies after GPU rendering.

Wi-Fi, Bluetooth, LTE, speaker/microphone, GPS, camera, actual battery/charging control and in-iOS USB file transfer/SSH are not claimed as tested iOS 26 features. The iOS 16 results in the root README do not establish support on iOS 26. The tested battery profile uses a static fallback.

Validate the export with `python3 ios26/tools/apply-kernel-overlay.py`. Apply it only to a clean checkout of the pinned Apple tag using `--xnu PATH --apply`; the patch history is not a complete alternative clean-tree series. Generate the ignored private GPU firmware header separately. The incremental kernel build script requires pre-existing darwin-xnu-build dependencies; a fresh-machine end-to-end build has not been validated.

Apple system files, SDKs, shared caches, device trees, vendor firmware, proprietary UEFI inputs, compiled ROMs, personal logs and partition backups are excluded. This is a source update, not a flashable ROM or a one-command complete image builder. No automated partition writer is included. Preserve original per-file licenses and the existing repository license files.
