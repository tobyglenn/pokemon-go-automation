# PoGO Fleet for Windows

Run Android automation on a Windows 10 or 11 x64 PC with .NET Framework 4.8. PoGO Fleet starts its own local Python host and discovers Android phones connected to this computer. No Mac, pairing token or separate Python installation is required. iPhone workflows remain on macOS.

## Connect Android phones

1. Extract the **entire Windows package** into a folder on your PC. Keep `PoGOFleet.exe`, `host.py`, the `runtime` directory and the workflow files together.
2. Launch **PoGOFleet.exe**. If ADB is missing, review the [Android SDK License Agreement](https://developer.android.com/studio/terms) and choose **Accept and download** to install the verified tools from Google in `%LOCALAPPDATA%\PoGO Fleet\state\android-sdk\platform-tools`. The dashboard automatically scans again. Choose **Not now** to defer, then use **USB setup** to retry. For manual installation, extract [Google's Platform Tools](https://developer.android.com/tools/releases/platform-tools) beside the executable. Existing Android Studio SDK installations and ADB on PATH are detected.
3. Enable **USB debugging** under Android Developer options. Unlock each phone, connect it with a USB data cable and accept the authorization prompt for your PC. Install your phone manufacturer's USB driver if Windows does not recognize it.
4. If a phone is missing, check the status line and click **USB setup**. After fixing authorization, click **Refresh**. Restart the app after changing PATH. The host generates local profiles for authorized phones. Each name combines the phone model with a short identifier so two phones of the same model can be distinguished.

Screen recognition uses offline Windows OCR. If needed, install the English (United States) OCR feature in **Settings → Time & language → Language & region → English (United States) → Language options**.

## Plan and run

Select a single available phone or check **All available phones**. Choose **Starter (no trades)** for the morning routine. It skips both special trades and ordinary trades. Each of its ten steps is also available individually, in sequence.

1. GO Plus reconnect
2. Buddy care
3. Training battle
4. Mega Evolution
5. Gym feeding
6. Item bag cleanup
7. Claim research rewards
8. Gifts
9. GO Battle League
10. Second buddy round

Click **Plan** and review the target names and steps in the lower pane. Open the game on the map on each phone before running. **Run** asks for confirmation and lists the exact phones included at that moment. If availability changes since your plan, cancel and repeat the plan. Phones attached later do not join the job. Starter can consume items, claim rewards and change inventory. Item bag cleanup and Gifts can discard items. GO Battle League can transfer eligible Pokémon during storage cleanup before battles. These actions can also occur when those steps run individually.

Select a job to see its recent output. The view refreshes every three seconds. **Stop job** uses Windows `taskkill /T /F` to terminate the selected job and its child processes immediately. It affects every phone in that job and cannot undo game actions. Check each screen before restarting. Check the job list before retrying a timed-out request. Finish or stop jobs before closing the window, which closes the local host. Keep device details and job logs private.

## Build and test the Windows interface

From the repository root on Windows, run

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File windows/build.ps1
```

The Windows .NET Framework compiler builds the unsigned interface at `windows/out/PoGOFleet.exe`. The script runs offline HTTP contract checks and verifies the initial window state with `--self-test`. The executable needs the rest of the package to run workflows.

To test a staged package containing the runtime, host and workflows, pass its directory to the build. This replaces its executable with the freshly compiled one and runs `--host-test` from a different working directory.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File windows/build.ps1 -PackageDirectory "C:\Builds\PoGO Fleet"
```

The host test starts Python, requests authenticated status over loopback and confirms a clean shutdown. It checks discovery without launching a game workflow. Physical device operation requires separate verification.
