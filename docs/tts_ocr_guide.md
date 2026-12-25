# TTS and OCR Integration Guide

This guide explains how to use and configure the Text-to-Speech (TTS) and Optical Character Recognition (OCR) features in the Discord bot.

## TTS Features

The bot speaks with Pocket TTS. Setup, settings and troubleshooting are in [TTS_SETUP.md](TTS_SETUP.md).

## OCR Features

The bot includes OCR capabilities for extracting text from image-based PDFs.

### System Requirements

For OCR functionality, the following dependencies are required:

- **Python packages**:
  - PyMuPDF (>=1.23.0)

- **System dependencies**:
  - tesseract-ocr: For text extraction from images
  - tesseract-data-eng: English language data for Tesseract (or other language packs as needed)

### OCR Soft Dependency

The OCR functionality is implemented as a soft dependency. If Tesseract is not available:

1. The system will still function normally for text-based PDFs
2. A warning will be logged when an image-based PDF is encountered
3. Only the text that can be extracted without OCR will be returned

## Troubleshooting

### OCR Issues

- **Missing text from PDFs**: If text is missing from PDFs, check:
  - Tesseract is installed and in your PATH
  - Appropriate language data is installed
  - The PDF contains actual images (not just formatted text)

## Installation

All Python dependencies can be installed with:

```bash
uv sync --frozen
```

For system dependencies on Arch Linux:

```bash
sudo pacman -S tesseract tesseract-data-eng
```

## Testing

The TTS and OCR functionality can be tested using the included test suite:

```bash
# Run TTS tests
python -m pytest tests/test_tts_*.py -v
```
