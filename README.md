# realtime-pdf-editor
A responsive desktop PDF editor with real-time text editing, high-quality PDF rendering, annotations, and PDF-native saving.
# Real-Time PDF Editor

A desktop PDF editor built with Python, Tkinter, PyMuPDF, and Pillow.

The application opens PDF files directly inside the GUI and allows users to
select and modify existing PDF text while keeping the original PDF content
native instead of converting entire pages into images.

## Features

- Open PDF inside the application
- Real-time text editing
- Add text
- Delete text
- Text color
- Font size
- Search PDF text
- Zoom
- Page navigation
- Page thumbnails
- Rectangle tool
- Line tool
- Image insertion
- Undo / redo
- Save As
- Multi-page PDF support
- PDF-native output
- Original PDF remains untouched

## Quality

The editor does not convert complete PDF pages into PNG or JPEG files.

Existing PDF text, vector graphics, and other native PDF content remain
PDF-native wherever possible.

Edited text is reconstructed only in the affected region.

## Requirements

- Python 3.10+
- PyMuPDF
- Pillow
- Tkinter

## Installation

Clone the repository:

```bash
git clone https://github.com/YOUR_USERNAME/realtime-pdf-editor.git
cd realtime-pdf-editor
