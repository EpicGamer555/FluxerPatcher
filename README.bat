@echo off
setlocal EnableExtensions
cd /d "%~dp0"
set "VERSION=0.5.38"
title Fluxer Patch Bridge - Tutorial v%VERSION%
color 0F
cls

echo ================================================================
echo         FLUXER PATCH BRIDGE - READ ME AND TUTORIAL
echo ================================================================
echo.
echo   Version: %VERSION%
echo.
echo This folder is a patch runner for your own Fluxer install.
echo It is NOT a Fluxer fork and it does NOT bundle Fluxer.
echo.
echo What it does, safely:
echo   1. Checks whether reviewed patches fit your Fluxer build.
echo   2. Applies them with automatic per-patch backups.
echo   3. Can roll the whole apply back.
echo.
echo Patches are validated against the code they edit, so a new Fluxer
echo build still works. If the edited code changed, the bridge says so
echo and refuses it rather than guessing. Nothing is installed blindly.
echo.
echo Press any key to continue...
pause >nul

cls
echo ================================================================
echo                        WHAT IS IN HERE
echo ================================================================
echo.
echo   README.bat              This tutorial. Double-click to run.
echo   Run-Fluxer-Bridge.bat   The launcher. This is the one you use.
echo   patches\manifest.json   28 reviewed patches with target files
echo                           and version ranges.
echo   fluxer_patch_bridge\    The Python engine that does the work.
echo   README.md               Full written documentation.
echo   START-HERE.txt          Quick reference in plain text.
echo.
echo Keep this folder intact. The launcher finds the engine and the
echo manifest next to itself, so moving the whole folder is fine.
echo Do not delete or rename the subfolders.
echo.
echo Press any key to continue...
pause >nul

cls
echo ================================================================
echo                       BEFORE YOU START
echo ================================================================
echo.
echo 1. You need your own Fluxer installation. Patches are validated
echo    against the code they edit, so a new Fluxer build still works.
echo    If the edited code changed, that patch is reported and the
echo    bridge refuses it - by design, never blindly.
echo.
echo 2. Close Fluxer first. Some patches edit files Fluxer keeps
echo    locked, and the optional slim build replaces
echo    resources\app.asar outright.
echo.
echo 3. The Fluxer folder must be writable. Backups are written
echo    inside it, under .fluxer-patch-bridge\backups.
echo.
echo 4. Python 3 is required. The launcher offers to install Python
echo    3.13 automatically with winget. If that does not happen,
echo    install Python from https://www.python.org/downloads/ and
echo    enable "Add python.exe to PATH" during setup.
echo.
echo Press any key to continue...
pause >nul

cls
echo ================================================================
echo                    STEP 1 - RUN THE LAUNCHER
echo ================================================================
echo.
echo Double-click Run-Fluxer-Bridge.bat in this folder.
echo.
echo What happens next:
echo   - The launcher looks for Python 3. If it is missing, it asks
echo     whether to install it automatically with winget. Press Y
echo     for yes or N to quit.
echo   - You get a small menu with options 1 through 9 and Q.
echo.
echo Press any key to continue...
pause >nul

cls
echo ================================================================
echo                  STEP 2 - POINT IT AT FLUXER
echo ================================================================
echo.
echo The launcher asks for the Fluxer folder. You can paste any of:
echo.
echo   - The folder that contains Fluxer.exe, for example
echo     C:\Users\You\AppData\Local\fluxer_desktop\current
echo   - The full path to Fluxer.exe itself. The launcher uses
echo     its folder automatically.
echo   - A parent folder like fluxer_desktop. It finds the current
echo     installation folder for you.
echo.
echo A trailing backslash is fine.
echo.
echo After a valid path is saved, the launcher remembers it per
echo Windows user in:
echo     %%LOCALAPPDATA%%\FluxerPatchBridge\config.txt
echo It validates the saved path every time and offers to replace it.
echo.
echo Press any key to continue...
pause >nul

cls
echo ================================================================
echo                     STEP 3 - KNOW THE MENU
echo ================================================================
echo.
echo   1 - Check only. READ-ONLY. Changes nothing.
echo   2 - Dry run. Shows what would change. Still no changes.
echo   3 - Apply the patches. Creates backups, then edits files.
echo   4 - Roll back the last apply. Restores the backups.
echo   5 - Slim build preview (OpenAsar-style). No changes.
echo   6 - Slim build install. Replaces app.asar. Close Fluxer first!
echo   7 - Restore the original app.asar from the slim backup.
echo   8 - Backup cleanup. Prunes patch backups older than 30 days.
echo       In-app RAM GC is the index-gc-memory-20min patch (applied by option 3).
echo   9 - Toggle GPU (iGPU/Hardware). Saves your GPU choice; run 3
echo       (apply) after toggling to update normal startup.
echo   Q - Quit. No changes.
echo.
echo GPU selection (option 9):
echo   Hardware GPU (default) starts Fluxer with Chromium's
echo     --force_high_performance_gpu  (discrete RTX card).
echo   iGPU starts Fluxer with Chromium's
echo     --force_low_power_gpu         (integrated GPU).
echo   The choice is saved in %%LOCALAPPDATA%%\FluxerPatchBridge\gpu.txt.
echo   Developer flags also work from the command line:
echo     Run-Fluxer-Bridge.bat --igpu apply "C:\Path\To\Fluxer"
echo     Run-Fluxer-Bridge.bat --hardware-gpu --encode --decode apply "..."
echo   --encode adds --enable-features=AcceleratedVideoEncoder and
echo   --decode adds --enable-accelerated-video-decode to normal startup.
echo.
echo Rule of thumb: 1, read the output, 2, read it again, then 3.
echo.
echo Press any key to continue...
pause >nul

cls
echo ================================================================
echo                  STEP 4 - THE SAFE ORDER
echo ================================================================
echo.
echo Choose 1 (check). Every patch gets a line like:
echo.
echo   OK   patch-name: already applied
echo   OK   patch-name: launcher created and verified
echo   FAIL patch-name: target does not exist
echo.
echo Reading it:
echo   OK means the patch is present or its target still matches.
echo   FAIL means the file a patch edits has changed since the patch
echo   was written. The bridge will NOT apply that patch.
echo.
echo IMPORTANT: apply refuses the whole manifest if even one patch
echo FAILs. Nothing is applied - this keeps the result all-or-nothing
echo and rollback clean. So:
echo.
echo   - All OK: choose 2 to preview, then 3 to apply.
echo   - Any FAIL: do not choose 3. Read the FAIL lines. The usual
echo     cause is a Fluxer update that changed the code a patch edits
echo     ('this Fluxer build changed the code the patch edits').
echo     Most patches keep working across builds because they are
echo     validated by their replacement text, not by file hashes.
echo     A manifest updated for your build is the real fix.
echo.
echo Press any key to continue...
pause >nul

cls
echo ================================================================
echo                    STEP 5 - AFTER APPLY
echo ================================================================
echo.
echo Apply writes a timestamped backup per patch and records the
echo transaction in .fluxer-patch-bridge\state.json inside your
echo Fluxer folder. Then fully close and restart Fluxer.
echo.
echo 0.5.38 - Optional screen-share tone mapping. Quit Fluxer, apply with 3, not slim ASAR 6.
echo Create hdr-stream-fix.enabled beside Fluxer.exe and restart. Remove it and restart to disable.
echo 0.5.37 - Developer tooling: dev CLI (inspect/anchors/repin/test/build/verify-zip/roundtrip), AGENTS.md + docs. Patches unchanged.
echo 0.5.36 - Neural voice chain fix: re-apply brings back the .onnx/.wasm files the rx worker fetches.
echo 0.5.35 - Fluxer 2026.1230 support; opt-in HDR screen-share fix: create hdr-stream-fix.enabled next to Fluxer.exe.
echo 0.5.32 - Filter error and RAM fix; Apply with [3], then launch from your normal shortcut.
echo Noise cancel gear: People in call - Default, RNNoise or Off.
echo.
echo 0.5.21 - Idle-time routine GC, measure cleanup and gcMs in main.log.
echo.
echo 0.5.20 highlight - more frequent memory GC + logging:
echo index-gc-memory-5min-log upgrades the 0.5.18 GC script: default
echo interval is now 5 minutes (was 20), and a 30-second watchdog runs a
echo full GC when the JS heap reaches 150 percent of the post-GC baseline.
echo Every GC is logged as JSON in localStorage fluxer:gc-log and as a
echo [FluxerGC] line in the renderer console. main-gc-log-forward copies
echo those [FluxerGC] lines into main.log so heap before/after is visible
echo outside DevTools.
echo.
echo 0.5.19 highlight - lighter screen sharing (less CPU):
echo three screen-share patches: main-webrtc-zero-copy-capture turns on
echo ZeroCopyDesktopCapture and WebRtcAllowWgcUsingTexture on Windows (the
echo captured frame is not copied an extra time); renderer-screenshare-
echo encode-budget lowers the default screenshare preset from high (1080p)
echo to medium (720p) at the same 30 fps; renderer-screenshare-degrade-by-
echo resolution lets the encoder drop resolution instead of frames when it
echo cannot keep up (maintain-framerate), so a busy CPU no longer forces
echo full-resolution encoding. Custom quality settings still work.
echo.
echo 0.5.18 highlight - memory GC every 20 minutes:
echo the new index-gc-memory-20min patch runs a full V8 major GC in the
echo renderer every 20 minutes (window.__fluxerGC; clears the resource
echo timing buffer and logs heap before/after) and main-gc-expose-gc adds
echo --js-flags=--expose-gc so window.gc exists. Menu 8 is now labelled
echo backup cleanup (it only prunes old patch backups).
echo.
echo 0.5.17 highlight - survives Fluxer serving its BUNDLED renderer:
echo since Fluxer build 2026.1221.210856 the app retires the downloaded
echo renderer module (main.log: "bundled-renderer-preferred") and serves
echo app.asar.unpacked/dist/renderer instead, so patches written to the old
echo module store vanished and the audio overlay was gone. The bridge now
echo patches whichever renderer Fluxer will actually serve (bundled when it
echo is at least as new as the module build), remaps renamed chunks there by
echo signature too, and rollback restores every file byte-identically.
echo.
echo 0.5.16 highlight - the >100% suppression expander actually attenuates:
echo the noise floor tracker rose so slowly (~14 s) that its threshold sat
echo below the signal envelope for the whole session, so strength above
echo 100% did nothing audible. The floor is seeded on the first boosted
echo sample and rises in ~2 s (min-statistics drop instantly), so gaps
echo between speech are pulled down by up to 24 dB within seconds.
echo.
echo 0.5.15 highlight - removes the Echo cancel (AEC) stage added in 0.5.14:
echo on real streams it could run unstable and add echo/comb artefacts or
echo output bad samples that cut a track to silence, and its CPU made DTLN /
echo GTCRN / DFN3 chains slow enough to be trimmed and reloaded. The rx chain
echo is back to the proven three-stage code, and any bad (non-finite) worker
echo block is now zeroed so it cannot mute audio.
echo Suppression strength now goes to 200%: 0-100% is the wet/dry mix, and
echo above 100% an extra downward expander in the worklet pulls residual noise
echo down by up to 24 dB under the tracked noise floor (speech onsets untouched).
echo Saved stage selections reset to DFN3 (old AEC flag dropped).
echo.
echo 0.5.13 highlight - re-pinned for Fluxer build 2026.1220.190833 (renderer 50ca22e4).
echo Fluxer auto-updated the renderer module a few hours after 0.5.12, which
echo served a fresh unpatched index.html and made the rx overlay disappear.
echo All 35 patches are now re-pinned onto the new module: the six chunk
echo hashes moved (for example 54543df4 had become 8d4b7bc9, 16e7ecd9 had
echo become 5c8a3700), so the old pins stay in *_alt and the new chain
echo terminals are pinned. Overlay v10 (dB meter) and the Voice & Video
echo crash fix come along unchanged. 35 patches total.
echo.
echo 0.5.12 highlight - dB meter + Voice & Video settings crash fix.
echo The rx overlay (v10) now measures how much the filter actually cuts:
echo AnalyserNode taps before and after the chain, sampled every 400 ms.
echo The pill reads e.g. "Noise cancel (others): ON . active . DFN3 . -18.4 dB"
echo (also in the panel status line, diagnostics() and
echo __fluxerRxNS.reduction()). It stays hidden under -62 dBFS input and
echo holds the last value for 3 s after speech stops.
echo Opening Settings - Voice and Video no longer crashes the renderer:
echo the Noise suppression switch read bare localStorage, which Fluxer
echo deletes during boot; it now asks window.__fluxerRxNS.isEnabled() /
echo setEnabled(), so the switch survives. 35 patches total.
echo.
echo 0.5.11 highlight - re-pinned for Fluxer build 2026.1220.80308.
echo That build preloads one of its six fonts with fetchpriority="low"
echo already, so the index-boot-and-pwa-cleanup patch no longer matched
echo (check: FAIL index-boot-and-pwa-cleanup) and the overlay vanished
echo after the update. Each of the five remaining font links is now
echo edited by URL and the whole index.html chain is re-hashed for the
echo new build; the old 9ffb build (2026.1219.232135) stays valid as
echo an alt pin.
echo.
echo 0.5.10 highlight - fixes the "too slow" fallback that hit every
echo call in 0.5.9: re-selecting stages gave every track the SAME
echo inference worker, so results arrived late and the watchdog
echo switched tracks to RNNoise. Now each track reserves its own
echo worker (pool of 8), a worker only attaches once its models are
echo loaded, the buffer holds 128 ms of jitter, and the watchdog
echo trims stages before ever falling back - and never blames the
echo chain for a late result from a fast worker. Logs now persist.
echo.
echo 0.5.5 highlight - works with ANY Fluxer build. Patch hash pins and
echo the manifest version range are now advisory: check and apply
echo validate each patch against the file's actual content, so a new
echo Fluxer build no longer fails with a hash mismatch. Patterns that
echo depend on minified names use old_regex with {{N}} back-references,
echo and the app.asar patch finds its renamed chunk by content. The
echo slim build (openasar) also accepts newer archives and prints a
echo note instead of refusing. Re-pinned 3 patches for current Fluxer.
echo.
echo 0.4 highlight - receive noise suppression now chains three neural
echo models on every incoming voice stream: DeepFilterNet3, GTCRN and
echo DTLN (about 100 ms of delay, compensated automatically). The voice
echo pill toggle, Alt+Shift+N and the Settings switch work as before.
echo If the neural chain cannot start, the RNNoise engine takes over.
echo.

echo 0.3.2 fix - menu option 3 closed the window instead of applying
echo (it jumped to a missing label). The GPU/iGPU toggle is back as menu
echo option 9 and now really works: your choice is saved in
echo %%LOCALAPPDATA%%\FluxerPatchBridge\gpu.txt and written into both
echo startup settings the next time you apply.
echo   Hardware GPU (default) -> --force_high_performance_gpu
echo   iGPU (integrated)      -> --force_low_power_gpu
echo.
echo 0.3.1 fix - Fluxer refreshed its renderer module and renamed the
echo files the patches pin to. The bridge now matches patches by a
echo content signature and re-resolves the new file names, so check,
echo dry run and apply work again after renderer updates. Pinned
echo hashes were refreshed for the 2026.1213.22759 renderer build.
echo.
echo 0.2 highlight - receive noise suppression is now configurable
echo inside Fluxer:
echo.
echo   Open Fluxer, go to Settings, Voice and Video, Voice channels.
echo   There is a Noise suppression switch there. It defaults to ON,
echo   is saved in Fluxer's own settings so it survives restarts,
echo   and the in-call voice pill follows it and drives the
echo   receive-side noise suppression.
echo.
echo If that switch is missing after applying, the patches that add
echo it are not active - run 1 (check) and look at
echo voice-incoming-noise-suppression-ui and its follow-up patches.
echo.
echo Press any key to continue...
pause >nul

cls
echo ================================================================
echo                 THE OPTIONAL SLIM BUILD
echo ================================================================
echo.
echo This is separate from the patches above. It rebuilds
echo resources\app.asar: unused npm packages are removed (for this
echo build the archive shrinks from about 15.2 MB to 3.3 MB) and two
echo heavy npm modules are replaced with small hand-written shims.
echo.
echo Before installing, the build scans the app for tracking and
echo crash-reporting code. If any is found, the install is refused.
echo.
echo How to use it:
echo   1. Close Fluxer completely.
echo   2. Choose 5 to preview the result. No changes.
echo   3. Choose 6 to install. The original app.asar is backed up
echo      first, under .fluxer-patch-bridge\backups\openasar-time.
echo   4. If something is wrong, choose 7 to restore the original.
echo      It refuses if the archive changed since the install.
echo.
echo Press any key to continue...
pause >nul

cls
echo ================================================================
echo                    ROLL BACK AND SAFETY
echo ================================================================
echo.
echo Roll back the last apply with 4. It restores the files from that
echo transaction's backups - original bytes, one slot per patch.
echo.
echo The slim build has its own undo: 7 restores the original
echo app.asar. It does not touch the patch backups.
echo.
echo Safety rules:
echo   - Keep the backups until you are sure everything works.
echo   - Never edit files under .fluxer-patch-bridge by hand.
echo   - The bridge is strict on purpose: hash mismatch or a FAIL
echo     patch means refuse, not force.
echo   - Only point it at Fluxer installs you own or control.
echo.
echo Press any key to continue...
pause >nul

cls
echo ================================================================
echo                       TROUBLESHOOTING
echo ================================================================
echo.
echo "Folder not found" - you pasted the wrong path. Try pasting
echo   Fluxer.exe itself, or the fluxer_desktop parent folder.
echo.
echo "Python could not be installed" - install Python 3 manually
echo   from python.org and enable Add python.exe to PATH, then run
echo   the launcher again.
echo.
echo FAIL this Fluxer build changed the code the patch edits - see
echo   STEP 4. The bridge refuses to apply rather than patch blind.
echo.
echo Nothing happened after apply - Fluxer was probably still running.
echo   Fully exit Fluxer (tray icon as well) and restart it.
echo.
echo Press any key to continue...
pause >nul

cls
echo ================================================================
echo           QUICK REFERENCE AND TERMINAL COMMANDS
echo ================================================================
echo.
echo Menu actions as one-liners (path in quotes):
echo.
echo   Run-Fluxer-Bridge.bat check "C:\Path\To\Fluxer"
echo   Run-Fluxer-Bridge.bat dry-run "C:\Path\To\Fluxer"
echo   Run-Fluxer-Bridge.bat apply "C:\Path\To\Fluxer"
echo   Run-Fluxer-Bridge.bat rollback "C:\Path\To\Fluxer"
echo.
echo Full docs: README.md and START-HERE.txt in this folder.
echo.
echo Developers: run the test suite with
echo   python -m unittest discover -s tests -v
echo.
echo ================================================================
echo        YOU ARE READY. START WITH CHECK (OPTION 1).
echo ================================================================
echo.
set /p GO=Run a safe check now? It changes nothing. [Y/N]: 
if /i not "%GO%"=="Y" goto :done

set /p ROOT=Paste the full path to your Fluxer folder or Fluxer.exe: 
if not defined ROOT goto :done
call "%~dp0Run-Fluxer-Bridge.bat" check "%ROOT%"
echo.
echo That was the safe check. Next: choose 2 (dry run), then 3 (apply)
echo only if every line was OK.
echo.

:done
echo.
echo Thanks for reading. Re-run this tutorial any time by
echo double-clicking README.bat.
echo.
pause >nul
exit /b 0
