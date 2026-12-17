# Windows build

The project can be packaged as a portable folder using PyInstaller. Build it on
Windows with the same Python environment used to install the pinned dependencies.

```powershell
python -m pip install -r requirements-windows.txt
.\build_windows.ps1
```

If the dependencies were installed into a different Python environment, pass
its executable path to the build script:

```powershell
.\build_windows.ps1 -Python "C:\path\to\python.exe"
```

The finished application is in `build_windows\dist\NoMoreType\`. Run
`NoMoreType.exe`; keep the whole folder together because it also contains
`scan_fonts_v2.exe` and PyInstaller runtime files.
The same folder is packaged as `build_windows\NoMoreType-Windows.zip`.

This package does not include font files or a prebuilt search database. The
application stores its database and letter bases under
`%LOCALAPPDATA%\NoMoreType\scan_out`, which is writable and survives replacing
the application folder. Add a local font collection in the app to scan it and
build the letter bases.
