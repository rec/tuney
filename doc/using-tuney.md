# Install Tuney

For the desktop app, download the archive for your platform from
[Releases](https://github.com/rec/tuney/releases). Extract it and open
Tuney from inside the extracted folder. Type a few letters to play.

## Command line

Install [Python 3.13 or later](https://www.python.org/downloads/) and
[pipx](https://pipx.pypa.io/stable/installation/). On Linux, also install
PortAudio (`libportaudio2` on Debian or Ubuntu).

On macOS or Linux, run

```sh
pipx install --python python3 tuney
```

On Windows, run

```powershell
pipx install --python python tuney
```

Play a phrase, then open the [desktop instrument](recording.md).

```sh
tuney "Hello, world"
tuney --gui
```
