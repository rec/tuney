# tuney issues

All nine findings from the source review of `f2e0484` have fixes in this update.
The macOS test suite passed with 665 tests. The new MIDI and speech regression
cases use fake backends.

## P1: MIDI notes left sounding after replay stops

Fixed. Replay records the port, channel, and note of each successful MIDI
note-on. It releases outstanding notes when replay stops or reaches a loop
boundary. Repeated cleanup sends no duplicate releases. Tests cover both paths
with a fake MIDI output and a nondefault channel and note offset.
[Replay delivery and cleanup](../tuney/app/key_recorder.py).

## P2: Recording overflow discarded accepted audio

Fixed. Queue overflow blocks further submissions while the writer drains the
accepted blocks. The overrun still reaches the caller and audio diagnostics.
The overflow test checks that both accepted blocks reach the WAV file.
[Recording](../tuney/audio/recording.py).

## P2: Fired GUI timers accumulated until the window closed

Fixed. A single-shot timer now schedules its own deletion before invoking its
callback. The cancellation path also schedules deletion.
[GUI timer lifecycle](../tuney/ui/main_window.py).

## P2: Cancelled exports could leave the window busy

Fixed. The normal GUI poll path now sends a kill if the worker survives the
termination grace period. Polling reaps the worker and cleans up scratch files
when it exits. Tests cover escalation without waiting in the poll call and
preservation of a destination during cancellation.
[Export cancellation](../tuney/app/export_job.py).

## P2: Speech preparation dropped requests and could render them twice

Fixed. A single worker handles the latest pending preparation and any waiting
replay. A replay waiting for the same request shares the render. The regression
test queues a second request during the first render and verifies that replay
receives it from the same worker. An active native render runs to completion.
[Speech preparation](../tuney/audio/player.py).

## P2: Sequencer startup could undo a stop request

Fixed. Startup initializes the running state and cancellation event before
dispatching the thread. A deterministic test stops replay before the worker
enters and checks that no events are delivered.
[Runnable lifecycle](../tuney/app/runnable.py),
[sequencer](../tuney/time/sequencer.py).

## P2: Missing speech could go unnoticed in a successful export

Fixed. A missing or zero-frame speech file raises an error identifying the
phrase. Export uses its existing failure path to preserve the destination, and
the CLI reports the error through its normal error handler.
Tests cover both forms of missing audio and preservation on worker failure.
[Speech rendering](../tuney/audio/speech.py),
[export publication](../tuney/app/export_job.py).

## P3: Audio status history grew without limit

Fixed. Audio diagnostics count all callback status reports and retain the most
recent 64 messages.
[Audio diagnostics](../tuney/audio/diagnostics.py).

## P3: CLI and GUI duplicated recording metadata generation

Fixed. CLI playback now uses the shared recording comment builder at the
existing start-time boundary.
[Recording metadata](../tuney/app/app_playback.py).

## Additional work beyond the prompt

None.
