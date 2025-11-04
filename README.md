# Snapchat Memories Downloader

A Python GUI application for downloading media files from Snapchat HTML export files (memories_history.html) since Snapchats javascript is broken.

## Features

- ✅ GUI interface with progress tracking
- ✅ Multi-worker concurrent downloads
- ✅ Automatic ZIP archive extraction
- ✅ Flatten file structure option
- ✅ Resume functionality (skips already downloaded files)
- ✅ Name conflict resolution
- ✅ Retry logic with exponential backoff
- ✅ Progress bars per worker
- ✅ Status messages and logging

## Installation

1. Install Python 3.8 or higher
2. Install dependencies:
```bash
pip install -r requirements.txt
```

## Usage

1. Run the application:
```bash
python memories_downloader.py
```

2. Click "Browse" to select your HTML file
3. Choose number of workers (1-10)
4. Choose whether to flatten file structure
5. Click "Test Download (20 files)" or "Download All"
6. Select output directory when prompted

## Building as Single EXE

To build a single executable file using PyInstaller:

1. Install PyInstaller:
```bash
pip install pyinstaller
```

2. Build the EXE:
```bash
pyinstaller --onefile --windowed --name="MemoriesDownloader" memories_downloader.py
```

Or for a more optimized build with icon:
```bash
pyinstaller --onefile --windowed --name="MemoriesDownloader" --icon=icon.ico memories_downloader.py
```

The executable will be in the `dist` folder.

## How It Works

1. **Parses HTML**: Extracts download URLs from `onclick="downloadMemories(...)"` attributes
2. **Downloads Files**: Uses GET/POST requests with proper headers (`X-Snap-Route-Tag: mem-dmd`)
3. **Extracts Archives**: Automatically detects and extracts ZIP files
4. **Handles Structure**: Can flatten or preserve folder structure
5. **Resume**: Skips files that already exist
6. **Retry**: Automatic retry with exponential backoff for failed downloads

## Requirements

- Python 3.8+
- tkinter (usually included with Python)
- beautifulsoup4
- requests
- lxml

