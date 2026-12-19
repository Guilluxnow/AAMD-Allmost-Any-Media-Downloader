# YouTube Downloader

A universal video and audio downloader with a graphical interface, built with Python and yt-dlp.

## Features

- **Cross-platform GUI**: Tkinter-based interface for Windows, macOS, and Linux
- **Multiple format support**: Video (MP4, WebM), Audio (MP3, M4A/AAC)
- **Automatic subdirectory creation**: Creates `vidéos/` and `music/` folders automatically
- **Rich metadata handling**: 
  - Complete audio tags (Artist, Title, Album, Year, Genre, Track Number, Cover Art)
  - Scrapes iTunes and MusicBrainz for enhanced metadata
  - Supports ID3v2.3 (MP3) and M4A (AAC) formats
- **Playlist support**: Download entire playlists with individual track handling
- **Batch processing**: Sequential or parallel download queue with thumbnails
- **Resume capability**: Automatic saving and resuming of downloads (.part files)
- **Browser extension bridge**: Local HTTP server (127.0.0.1:58765) for Chrome/Firefox extensions

## Requirements

- Python 3.7+
- yt-dlp with optional dependencies:
  ```bash
  pip install -U "yt-dlp[default,curl-cffi,deno]"
  ```
- Additional libraries:
  ```bash
  pip install mutagen pillow
  ```

## Installation

1. Clone or download the repository
2. Install required Python packages:
   ```bash
   pip install -U "yt-dlp[default,curl-cffi,deno]" mutagen pillow
   ```
3. Run the application:
   ```bash
   python video_downloader.py
   ```

## Usage

1. Enter a YouTube URL in the input field
2. Click "Analyser" to analyze the video
3. Select output format and quality
4. Choose download destination folder
5. Click "+ Ajouter à la file" to add to download queue
6. Use "Reprendre tout" to start downloads

## Browser Extension Support

The application includes a local HTTP bridge server that allows Chrome/Firefox extensions to send URLs for downloading. The bridge listens on `127.0.0.1:58765`.

### Chrome Extension Installation

1. **Run the installation script**:
   - Double-click `install_native_host.ps1` in the main directory
   - When prompted, open Chrome/Edge extensions page (`chrome://extensions`)
   - Enable "Developer mode" (toggle in top-right)
   - Find the "Video Downloader Bridge" extension and copy its ID

2. **Complete installation**:
   - Paste the extension ID when prompted by the script
   - The script will register the extension for Chrome/Edge

3. **Usage**:
   - When browsing YouTube, right-click on a video
   - Select "Télécharger avec Video Downloader" from the context menu
   - Choose download format and quality
   - The download will be queued in your main application

### Firefox Extension

The Firefox extension is currently incomplete and not functional. While the manifest file exists, it lacks the necessary implementation to work with the downloader application.

## Directory Structure

- `vidéos/` - Video downloads
- `music/` - Audio downloads with metadata tags
- `.video_downloader_state.json` - Download queue and settings persistence

## Dependencies

- yt-dlp: Video downloading library
- mutagen: Audio metadata handling
- Pillow (PIL): Image processing for thumbnails and cover art
- curl_cffi: For impersonating browsers when needed
- deno: For certain YouTube downloads

## License

This project is licensed under the MIT License.