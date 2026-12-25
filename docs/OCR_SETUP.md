# Reading scanned PDFs

A PDF that is only pictures of pages is read with Tesseract. Nothing else in the bot uses it: pictures go to a vision model.

## Install

Only the program and its language files are needed, no Python package.

| System | Command |
| --- | --- |
| Arch | `sudo pacman -S tesseract tesseract-data-eng` |
| Debian, Ubuntu | `sudo apt-get install -y tesseract-ocr` |
| macOS | `brew install tesseract` |
| Synology (Entware) | `opkg install tesseract tesseract-data-eng` |

Check it with `tesseract --list-langs`: `eng` has to be in the list.

Entware's Tesseract looks for its language files in the current folder. The bot tells it where they are
(`../share/tessdata` next to the program), so nothing needs setting. `TESSDATA_PREFIX` wins when you do set it.

## How it works

- Pages are read at 300 dpi in grey, two at a time. On the NAS a page takes about 1.3 seconds.
- It stops after 90 seconds, or a minute before the reply's own time limit. What was read by then is used, and the
  model is told how many pages are missing.
- In a PDF with both, typed pages are read directly and only the scanned ones go through Tesseract.

## When it does not work

The reason is in the log as `doc.parse.failed`, and the model gets it too:

| Reason | Fix |
| --- | --- |
| `Tesseract (text recognition) is not installed` | Install it, make sure the bot's `PATH` has it, restart the bot |
| `Tesseract failed: Error opening data file` | The language files are missing |
| `There was no time to read this scan` | The rest of the message used up the time; send the file on its own |
