# PoGO Fleet Companion for Windows

Control a running [PoGO Fleet Mac](../macos/README.md) from a Windows 10 or 11 desktop with .NET Framework 4.8. The Mac runs the automation and connects to the phones. This first Windows version does not run USB workers on the PC or replace Xcode, ADB or Appium on the host.

## Connect

1. Open PoGO Fleet on the Mac, configure the phones, and allow local network access. Choose **Fleet & Setup → Copy Fleet Token**. Transfer it privately.
2. Launch **PoGOFleet.exe**. Enter the Mac's bridge URL, for example `http://your-mac.local:8795`, and paste the token. If the hostname fails, use the Mac's LAN IP address.
3. Check the destination before connecting. The default bridge uses plain HTTP. Anyone observing that traffic can read the token and logs. Use only a trusted private network. Never forward the bridge port to the internet. A trusted HTTPS endpoint is also supported. The app keeps credentials in memory for the connection and does not save them to disk.
4. Select one available, registered phone on that Mac. Choose Buddy care, Gifts, GO Plus, Training battle, Gym feeding or GO Battle League. Click **Plan** and review the job output. **Run** requires separate confirmation and can spend items or change the game. Only the selected phone is targeted.
5. Select any job to see recent output. The view refreshes every three seconds. **Stop job** requests a graceful stop of the entire selected host job, including jobs started elsewhere. Disconnecting or closing the app leaves jobs running. If a request times out, check the host job list before repeating it.

## Build and test

From a Windows checkout run

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File windows/build.ps1
```

The script uses the Windows .NET Framework compiler, tests the HTTP contract with a fake handler, compiles the graphical app and checks its disconnected startup state. The only file needed to launch is `windows/out/PoGOFleet.exe`. Local builds are unsigned. A successful build does not verify network access or physical phone operation.
