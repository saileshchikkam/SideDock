# Third-party software shipped with SideDock

SideDock is MIT-licensed. Its optional OCR workflow is implemented using
[Tesseract OCR](https://github.com/tesseract-ocr/tesseract), a third-party
project under the Apache License, Version 2.0, and an English language model
from the Tesseract tessdata distribution. Tesseract and its underlying image
processing libraries retain their own copyright and license terms.

The Windows installer and portable executable bundle Tesseract for offline
text recognition. No OCR image or text is sent to a remote service.

See the upstream [Tesseract LICENSE](https://github.com/tesseract-ocr/tesseract/blob/main/LICENSE)
and [Tesseract tessdata](https://github.com/tesseract-ocr/tessdata) project
for detailed attribution, licenses, and source code. Retain the applicable
third-party notices when redistributing builds.

## Offline voice notes

The Windows package includes Whisper.cpp v1.7.6 (MIT), built from source commit
`a8d002cfd879315632a579e73f0148d06959de36`, and OpenAI Whisper Small English
weights quantized to Q5_1, obtained from the upstream ggerganov/whisper.cpp
model repository. Both code and model are distributed under MIT terms.
The upstream license files accompany the runtime. Sources:
https://github.com/ggml-org/whisper.cpp and https://github.com/openai/whisper.
Microphone audio is processed locally in memory only; no cloud service is used.
