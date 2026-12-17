# System Monitor

A local system monitor for Windows, Linux, and macOS. It shows CPU, memory, disk, swap, processes, network use, and signs of a rising memory leak. The dashboard can end a task, open a program's folder, and follow the system light or dark theme.

The terminal menu is still there. The window is `gui.py`.

## Run it when Python is installed

```bash
pip install -r requirements.txt
python gui.py
```

The terminal menu:

```bash
python system.py
```

The same window from the terminal menu:

```bash
python system.py --gui
```

Python 3.6 or newer is enough for the terminal menu. The window needs the libraries in `requirements.txt`.

## Run it on a Windows PC that has no Python

The folder `stick` is a finished Windows program. It does not need Python.

1. Copy the whole `stick` folder to the other PC, a USB stick, or a shared drive.
2. On that PC, open the folder and double-click `Start System Monitor.bat`.

Copy the folder, not only the bat file. `SystemMonitor.exe` and the `_internal` folder next to it are the program. The folder is about 70 MB. NTFS, exFAT, and FAT32 all have room for it.

It runs from a USB stick and from a shared drive. Keep the stick plugged in, or the shared drive connected, while the window is open. Use the bat file or double-click `SystemMonitor.exe` inside that same folder. A shortcut that starts in a different folder can fail to find the files beside the program.

The first launch may show a Windows SmartScreen prompt because the program is not signed. Choose More info, then Run. If a company PC blocks programs that start from a network folder, copy `stick` to the local disk and start it there.

This `stick` folder is Windows only. A Windows build cannot start on Linux or macOS.

`stick`, `build`, and `dist` are left out of git. They are built on the computer that will run them.

## Build the Windows program and the bat file

On a Windows PC that has Python:

```bat
python -m pip install -r requirements.txt pyinstaller
python -m PyInstaller --noconfirm --clean --windowed --name SystemMonitor --collect-all customtkinter gui.py
```

PyInstaller writes `dist\SystemMonitor\`. Copy that folder to `stick`, then copy `Start System Monitor.bat` into it:

```bat
robocopy dist\SystemMonitor stick /E
copy /Y "Start System Monitor.bat" "stick\Start System Monitor.bat"
```

`Start System Monitor.bat` changes to its own folder and starts `SystemMonitor.exe` beside it. From the project folder it also looks in `stick` and `dist\SystemMonitor`. That is why the same bat works on a USB stick and on a shared drive.

## Build the Linux program and the shell file

A Linux program has to be built on Linux. The Windows `stick` folder will not run there.

On the Linux PC:

```bash
python3 -m pip install -r requirements.txt pyinstaller
python3 -m PyInstaller --noconfirm --clean --windowed --name SystemMonitor --collect-all customtkinter gui.py
chmod +x start-system-monitor.sh
./start-system-monitor.sh
```

The built program is `dist/SystemMonitor/SystemMonitor`. To carry it on a USB stick or a shared drive, copy that whole `dist/SystemMonitor` folder and `start-system-monitor.sh` into one folder. `start-system-monitor.sh` starts the program beside it, then `dist/SystemMonitor/SystemMonitor`, then `python3 gui.py` if Python is installed.

## Build the macOS program and the command file

A macOS program has to be built on a Mac.

```bash
python3 -m pip install -r requirements.txt pyinstaller
python3 -m PyInstaller --noconfirm --clean --windowed --name SystemMonitor --collect-all customtkinter gui.py
chmod +x "Start System Monitor.command"
open "Start System Monitor.command"
```

`Start System Monitor.command` is the double-click file for Finder. It looks for `SystemMonitor` beside it, then in `dist/SystemMonitor`, then uses `python3 gui.py`. Copy the whole `dist/SystemMonitor` folder and the `.command` file together onto a USB stick or a shared drive.

The first time, macOS Gatekeeper may block the unsigned program. Right-click `SystemMonitor` and choose Open.

## What the window shows

- Overview: CPU, memory, disk, and swap.
- Processes: search, filters, file location, end task, and a right-click menu.
- Network: machine totals, which programs are connected, and per-program byte rates after an administrator restart on Windows.
- Investigate: cache, disk queue, buffer drops, GPU, and processes whose memory keeps rising.
- Alerts: open the process named in a warning.
- Memory: the largest processes. Double-click a row to open it.

Appearance follows the system theme, or you can choose Light or Dark.
