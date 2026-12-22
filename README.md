# Better Win Clipboard

An enhanced, lightweight Windows clipboard history manager (`Win+V` replacement), written in **pure Python** (Tkinter + direct Win32 API calls via `ctypes`). Runs **without administrator privileges** and **without third-party packages**.

## Features

- **Captures all common formats:** plain text, spreadsheets/tables (Excel, SSMS, web pages), images, and files copied from Explorer.
- **Preserves original formatting:** pasting restores all saved clipboard formats (e.g., Excel tables keep values, colors, bold text, and formulas).
- **Global hotkey (`Win+V` by default, configurable):** opens near the mouse cursor with two tabs:
  - **Recent:** sorted by last use; pasting an item moves it to the top.
  - **Pinned:** never expire; **drag and drop** to reorder.
- **Accent- and case-insensitive search:** start typing while the window is open to search across both tabs. Decrypted search text stays only in memory.
- **Edit text or table items:** pencil icon, right-click menu, or `Ctrl+E`. Editing converts the item to plain text and returns to the panel with the edited item focused.
- **Movable and resizable window:** drag the title bar to move or any edge/corner to resize. Size (and optional fixed position) is saved automatically.
- **Configurable retention:** defaults to 30 days since last use. Pinned items never expire.
- **Event-driven listening:** uses Win32 `AddClipboardFormatListener` and `RegisterHotKey` — no polling loop for clipboard capture.
- **System tray controls:** Open, Settings, Pause capture, Exit.
- **DPAPI encryption at rest:** stored text, thumbnails, and raw clipboard formats are encrypted with Windows DPAPI (bound to your Windows user account and machine). Deleted items are overwritten (`PRAGMA secure_delete=ON`).
- **Password manager awareness:** respects exclusion markers (`ExcludeClipboardContentFromMonitorProcessing`, `Clipboard Viewer Ignore`, and `CanIncludeInClipboardHistory = 0`) from tools like KeePass, Bitwarden, and 1Password, while ignoring Office's unconditional marker so Excel/Word copies still work.

## Keyboard Shortcuts (with the panel open)

| Key | Action |
|---|---|
| `↑` `↓` `PgUp` `PgDn` | Select item |
| `Enter` | Paste item (all formats) |
| `Shift+Enter` | Paste plain text only |
| `Tab` | Switch between Recent and Pinned |
| `Ctrl+P` | Pin or unpin |
| `Ctrl+E` | Edit text |
| `Delete` | Delete item (when search is empty) |
| `Esc` | Close panel |

## Files

| File | Purpose |
|---|---|
| `clipboard_history.pyw` | Main UI (window, tabs, drag-and-drop, editor, settings) |
| `win32_clip.py` | Win32 bridge (hidden listener window, hotkey, tray icon, clipboard read/write, paste) |
| `history.py` | DPAPI-encrypted SQLite storage, classification, search index, and DIB-to-PNG thumbnails |

## Data Location

Stored in `%LOCALAPPDATA%\ClipboardHistory\`:

- `history.db`: SQLite database (`CLIP` and `FORMAT` tables). All copied content is encrypted with Windows DPAPI; only type, timestamps, and sizes are stored in plaintext.
- `hash_key.bin`: DPAPI-encrypted random HMAC key used for deduplication without storing plaintext hashes.
- `config.json`: retention days, hotkey, max item size (MB), start with Windows, window size, and optional fixed position.
- `errors.log`: error log (since the app runs windowless via `pythonw`).

> **Security note:** DPAPI protects the database file if copied to another PC or another Windows user account. It does not protect against malware running under your own logged-in user account.

## Run

Requires Windows and Python 3.8+ (with Tkinter, included in the standard Windows installer).

```powershell
pythonw clipboard_history.pyw
```

With **Start with Windows** enabled (default), the app registers itself under `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` (no admin required). Running it again while already open simply brings up the panel.

If another app already owns the configured hotkey, a warning dialog is shown so you can close the conflicting app or pick a different hotkey in Settings.

## Known Limitations

- When text is present in a copy (such as Excel or Word selections), the extra preview bitmap attached by the app is skipped to save space.
- Images containing only `PNG` (without `CF_DIB`) show without a thumbnail, but paste normally.
