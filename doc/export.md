# Export a passage

Choose WAV to keep Tuney’s sound. Use `--silent` to render without opening
an audio device. Omit it to listen while you record.

```sh
tuney --silent --output hello.wav "Hello, world"
```

Choose MIDI to edit the notes in a sequencer or play them on another
instrument. MIDI export runs without live playback.

```sh
tuney --output hello.mid "Hello, world"
```

## From Python

Install Tuney in your Python environment with `python -m pip install tuney`.
This writes the WAV file in the current directory.

```python
from pathlib import Path
from tuney.app.app import App

App(text="Hello, world", silent=True, output=Path("hello.wav")).run()
```
