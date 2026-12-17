# NoMoreType

NoMoreType is a Windows desktop application for finding fonts by the visual
appearance of text. It provides font scanning, glyph databases, image-based
search, and a graphical interface.

## Requirements

- Windows
- Python 3.12 or 3.14
- Dependencies listed in `requirements-windows.txt`

## Setup

```powershell
python -m pip install -r requirements-windows.txt
```

## Run

```powershell
python image_search_gui.py
python scan_fonts_gui.py
```

## Build

See [BUILD_WINDOWS.md](BUILD_WINDOWS.md) for the Windows PyInstaller build
instructions.
