import ast
from pathlib import Path

source = Path('autoclipper.py').read_text(encoding='utf-8')
ast.parse(source)
required = [
    'faster_whisper', 'librosa', 'cv2', 'ffmpeg', 'ollama',
    'summary.json', 'clip_{index:02d}.mp4', 'word_timestamps=True',
]
for marker in required:
    if marker not in source:
        raise AssertionError(f'missing implementation marker: {marker}')
for filename in ['autoclipper.py', 'requirements.txt', 'README.md', 'config.yaml']:
    if not Path(filename).is_file():
        raise AssertionError(f'missing deliverable: {filename}')
print('AST and deliverable checks passed')
