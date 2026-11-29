# tuney issues

Static source review of `f2e0484`, 2026-11-29. Findings below describe reachable code paths. Device behavior and platform-specific failure modes were not exercised.

## P1: Stopping replay can leave external MIDI notes sounding

[KeyRecorder.on_replay](../tuney/app/key_recorder.py#L94) stops the sequencer and calls [Player.stop_all](../tuney/audio/player.py#L253), which releases only the synthesizer's voices. Stop replay between a MIDI note-on and its scheduled note-off: subsequent callbacks are discarded, while the external synth has already received the note-on. The same problem occurs when the loop window cuts off a release. Track the MIDI notes owned by replay and release them on stop and at loop boundaries. Verify with a fake output port, including a second stop with no outstanding notes.

## P2: A recording queue overflow discards audio already accepted

[Recording.write and its worker](../tuney/audio/recording.py#L25) share one error field for queue overflow and disk failure. When the producer finds a full queue it sets that field. The consumer then removes every previously queued block without writing it, even when the disk is healthy and catches up. The recording can lose up to a queue's worth of audio before the first rejected block. Stop accepting new blocks on overflow, drain the accepted prefix, and still report the overrun at close. A stalled writer and a small queue would make this deterministic to test.

## P2: Completed GUI timers accumulate for the lifetime of the window

[MainWindow._schedule_after](../tuney/ui/main_window.py#L169) parents each single-shot QTimer to the window. Firing removes the Python dictionary entry, but leaves the Qt child alive and connected. Only the cancellation path calls deleteLater(). Replay schedules one timer per delivered event, so looping can accumulate timers and retained callback arguments indefinitely. Dispose of each timer on firing as well as on cancellation. Verify that the live child timer count returns to baseline after deferred deletions run.

## P2: A cancelled export can leave the export UI busy indefinitely

[ExportJob.cancel](../tuney/app/export_job.py#L82) calls terminate once. If the child stays alive, poll keeps returning false. The timeout and kill escalation exist only in close, which [ExportDialog](../tuney/ui/export_dialog.py#L36) connects to application shutdown. Normal cancellation can therefore leave the window's saving flag set and the partial output on disk until the application exits. Start a cancellation deadline and advance shutdown from the existing polling timer. Check with a worker that remains alive after terminate.

## P2: Speech preparation can drop the latest request and duplicate active work

[PreparedSpeech.prepare](../tuney/audio/player.py#L30) replaces the requested value before checking whether a worker is running. If B arrives while A renders, B gets no worker and A's result is discarded. [Replay](../tuney/app/key_recorder.py#L154) treats a pending render like a cache miss and starts another thread. Repeated stop/start cycles can leave several renders producing audio and temporary files for obsolete replays. Give preparation and replay one bounded worker with a pending latest request. Verify that replacing A with B delivers B and that replaying B while it is pending starts no second render.

## P2: Stop can lose a race with sequencer startup

[Runnable.start](../tuney/app/runnable.py#L27) returns after launching a thread. If the caller stops it before the worker enters run, run sets the running flag back to true and [Sequencer._run](../tuney/time/sequencer.py#L35) clears the stop event. The cancelled thread then waits through the timeline and submits callbacks. Replay's identity check suppresses stale UI updates, but does not stop the worker. Initialize cancellation state before dispatching the thread and check it on entry. Test with a barrier between thread creation and execution.

## P2: Missing speech output silently becomes a successful export

[Speech rendering](../tuney/audio/speech.py#L94) skips a phrase if the engine creates no file or writes zero frames. If every phrase fails this way, render_speech returns None, the same result as an empty request. [The export worker](../tuney/app/export_job.py#L167) then renders the notes and reports success. Treat missing audio for a requested nonempty phrase as a rendering error and identify the phrase. Verify that the previous destination survives a failed export.

## P3: Audio status history grows without a limit

[AudioEngine.process_notifications](../tuney/audio/engine.py#L189) transfers callback status messages into [AudioDiagnostics.callback_statuses](../tuney/audio/diagnostics.py#L4). Repeated underflows append the same string throughout a long session. Draining the notification queue does not bound this list, and take_errors does not consume it. Keep a count and a bounded recent history if individual examples are needed.

## P3: CLI and GUI maintain duplicate recording metadata builders

[AppPlayback.run_cli](../tuney/app/app_playback.py#L146) constructs a timestamped TOML comment callback inline. [AppPlayback.output_comment](../tuney/app/app_playback.py#L228) implements the same fields, serialization and timestamp behavior for other callers. A change to recorded metadata currently needs two edits. Create the CLI callback once via output_comment() at the existing start-time boundary.

## Additional work beyond the prompt

None.
