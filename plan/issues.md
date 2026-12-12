# tuney code review

The resolution log covers all 33 findings from the 12 December 2026
review. The original descriptions and line references below it refer to
`023976c`. The review found no concrete lock cycle, native use-after-free,
dangling pointer or out-of-bounds access.

## Resolution log

- **1, 26** Reserved section paths are excluded from performance writes,
  deletes and snapshots. Discovery uses a shared ordered scan. Both section
  types and colliding JSON names are covered by preset tests.
- **2, 3, 15** The writer drains after shutdown, timed-out closes retain
  ownership and resume checks the WAV header. Recording tests force the
  timeout interleaving and verify recovery after a stalled write.
- **4, 16, 25** Settings replacement and undo pause capture before closing
  the player. A failed save leaves the take paused. Exit offers Save,
  Discard and Cancel. Presets reuse the state restoration path.
- **5** The bound desktop model drives selector and undo handling.
  Panel tests undo both a preset selection and a nested mapper edit.
- **6** Integer conversion clips, rounds and biases at the device boundary.
  The WAV tests check all four formats against the floating recording.
- **7–9, 27** Replay and CLI track successful sends per destination and
  release every outstanding press. MIDI files close held notes at the last
  tick. Input preserves the existing inverse offset and remembers each
  channel's mapped pitch until release.
  Settings changes route listener and speech work to the application.
  Panel edits and scale randomization retain live typed text.
  Tests use fake ports and verify keyboard listener start and stop.
- **11–14** Dropped or stalled speech terminates replay. A failing
  notification no longer strands pending work. Export polling reports
  a post-kill timeout and retains the job for cleanup. Speech preparation
  checks free space, writes bounded blocks to one temporary file and maps
  it once on success.
- **17** Startup and Swap share session decoding. The two-swap regression
  verifies loop settings and geometry in both directions.
- **22–24** Replay uses a bounded queue and incremental text updates.
  Each loop generates one timeline. Adjacent settings snapshots share the
  same unchanged score, including across redo.
- **10, 18** Tracked key releases precede shortcut handling. Clipboard
  state validates before taking a checkpoint, preserving redo on failure.
- **19, 28** Case-insensitive maps retain each normalized key's first
  position. Renamed effective_alphabet and note_for_index. Recording uses
  the presence of the take itself to decide whether to append.
- **20, 21** Nearest-note lookup checks endpoints and searches finite
  tables once, rejecting out-of-range values. Export treats an unset
  tuning type as computed, matching playback.
- **29** Removed the redundant ready-state function and the unused Loop
  class after checking the repository and sibling Python projects.
- **30–33** Updated the guide, documentation home, octave help and
  generated schema examples to match audio, MIDI and CLI behavior.

## Verification

The first batch passed 675 tests. The final local run of
`uv run --frozen pytest -q --tb=short` passed 693 tests on macOS with
Python 3.13. Ruff checks, formatting, pyupgrade and Git whitespace checks
passed. Type checking reported no errors and one existing warning about
the return value of `QFile.moveToTrash` in the config-file command.

The tests used offscreen Qt, simulated devices and WAV files. They covered
a 10,000-event replay burst, 32 speech segments sharing one mapping and
ten changes to the tempo of a 1,000-event score. Physical MIDI and audio
devices, global keyboard permissions, Windows and Linux remain unverified.

## Original findings at 023976c

## Fix first

### 1. Saving a full preset can silently overwrite a section preset

[Save dialog](../tuney/ui/file_commands.py#L99) and
[preset storage](../tuney/presets/preset.py#L43)

With an existing user file `choir.scale.toml`, save a performance preset
called `choir.scale`. The confirmation list hides section files, but the
writer accepts that name and replaces the same path. The new preset is then
missing from the performance list. Also, deleting a visible `choir.scale.json`
can delete the section TOML because deletion expands both extensions.

Reserve section suffixes when creating performance presets. Scope delete and
undo to the actual performance files, including existing JSON names. Check
both scale and tuning files byte for byte after save, delete and undo. Include
case variants on a case-insensitive filesystem.

### 2. Recording can lose the last accepted block without an error

[Recording.write, close and _write](../tuney/audio/recording.py#L30)

The worker times out on an empty queue. Before it checks the stop event,
the callback enqueues a block and close disables writes and sets the event.
The worker sees the event and exits with that block still queued. Even a
successful join can produce a short WAV.

After observing shutdown, drain until the now closed producer queue is
empty. Use a barrier to force the timeout, last write and close in that
order. Verify the final samples and frame count, including a full queue.

### 3. A timed-out writer can still own a file offered for save or reuse

[Player.stop_recording](../tuney/audio/player.py#L239),
[Recording.close](../tuney/audio/recording.py#L41) and
[AudioRecorder](../tuney/app/audio_recorder.py#L34)

The player drops its recorder before joining the writer. On timeout the
thread can still be writing. A second close returns immediately because
acceptance has stopped. A subsequent save can copy an unfinished WAV and
unlink its path. Clear and resume can also race the writer.

Track writer completion separately from accepting new blocks. Retain the
writer until it exits and block file operations while it owns the path.
Hold a fake writer past the timeout, retry save, then release the writer.
Only a finalized file should reach the destination.

### 4. The record light can stay on after capture stops

[History restore](../tuney/ui/history.py#L220),
[settings changes](../tuney/app/app_state.py#L83),
[player shutdown](../tuney/audio/player.py#L351) and
[transport](../tuney/ui/transport.py#L75)

Text undo, settings randomization and state replacement can close the
player, which stops capture. The retained audio recorder and transport
receive no pause transition. A second route is Save during capture.
[Save](../tuney/app/audio_recorder.py#L34) stops first, then copies.
If copying fails the callback never commits the transport change.

Make every stop update the transport, preserve the take and report save
errors. Record, undo, then play more notes. Either the notes must be in
the file or the display must already show a pause. Repeat with a failing
destination and verify that saving elsewhere recovers the take.

### 5. The desktop preset selector and settings undo miss the actual model

[Panel construction](../tuney/ui/layout.py#L215),
[preset command](../tuney/ui/control_panel.py#L687) and
[undo guard](../tuney/ui/control_panel.py#L1092)

The desktop supplies an `App`, a subclass of `Tuney`. Both guards require
the exact class name `Tuney`. The selector can change the preset label
without applying its settings. Ordinary panel edits skip their history
checkpoint. Nearby speech and cache logic instead tests for `App`.

Use the panel's bound application and model identity consistently. With the
real desktop model, select a preset with a distinctive tuning, verify the
pitch changes, undo it, then edit and undo a nested control.

### 6. Integer output formats can produce silence or a large DC offset

[Device formats](../tuney/audio/device.py#L65) and
[audio callback](../tuney/audio/engine.py#L312)

Casting a floating sample of 0.5 directly to int16 produces zero. For uint8
even a silent mix becomes 0 instead of the midpoint 128. Recording receives
the same cast buffer, so the damage also reaches the file writer.

Keep the recording signal in floating point. At the device boundary clip,
scale, round and bias as required by the selected format. Compare silence,
both polarities and peaks against float32 for all four integer types.
The scaled rounding in `~/code/enge/enge/render.py` around line 211 is a
useful reference. Its stereo 24-bit packing is specific to FLAC export.

## Playback, input and worker lifetime

### 7. Overlapping MIDI notes can still outlive Stop

[Sending](../tuney/app/app_playback.py#L96) and
[replay tracking](../tuney/app/key_recorder.py#L139)

The existing cleanup handles a single outstanding note per port, channel
and pitch. Two presses mapped to the same pitch send two note-ons even
when the local player declines the second. The second replaces the first
release in the dictionary. One release then removes the entire entry.
Stop sends nothing more to a receiver that stacks note-ons.

Balance successful sends per destination. Test two ons followed by Stop,
and two ons followed by one off and Stop. Verify unrelated channels and
ports remain untouched. Cover natural completion and loop restart too.

The [CLI](../tuney/app/app_playback.py#L245) discards the send result
and only cleans up local audio on interruption. Interrupt between press
and release and check the same balance. For [MIDI export](../tuney/midi/file.py#L30),
clearing a [duration](../tuney/app/text_timing.py#L38) removes the release
entirely. Define how to end these notes and check the saved track for
unmatched presses.

### 8. Input can stop after restoring settings

[Cached listener](../tuney/app/app_runtime.py#L52),
[cache clearing](../tuney/app/app_state.py#L175) and
[startup](../tuney/app/app.py#L59)

Restoring settings or randomizing the scale evicts the MIDI listener
without closing its port. The GUI next drains a newly constructed listener
that has never started. A backend retaining the old callback can keep the
old port and queue alive. Changing the input name also needs to rebind an
already open port.

Keep the listener when its configuration is unchanged. Otherwise release
held notes, close the old port and start the selected input if enabled.
Count opens, closes and delivered events across repeated restores using
fake ports. Also verify that toggling background keyboard capture after
startup actually starts and stops the global listener.

### 9. MIDI input loses channel identity and uses an output setting

[Listener](../tuney/midi/listener.py#L20) and
[note conversion](../tuney/midi/midi.py#L152)

In omni mode both the queue key and the callback collapse channels.
Hold pitch 60 on two channels and release one. The local voice can stop
while the second key is held. Dispatch also subtracts the output note
offset even with output disabled. Changing that offset between press and
release can release a different pitch.

Track input ownership by channel and source note, retain the mapped pitch
until release and specify whether input should follow output transposition.

### 10. Changing modifiers can swallow a key release

[Qt key handling](../tuney/ui/key_events.py#L48)

Press C normally, hold Control or Command, then release C. The shortcut
handler consumes the release before the held key is popped. V behaves the
same way. Route releases for tracked keys first. Check that ordinary copy
and paste shortcuts still produce no musical events.

### 11. Speech replay can poll forever

[Queue overflow](../tuney/audio/engine.py#L160) and
[replay completion](../tuney/app/key_recorder.py#L190)

When a full queue contains no removable press, overflow can clear a pending
`PlaySpeech` and insert `StopAll(finish_speech=True)`. The recorder still
waits for that playback object's position to advance. No callback owns it.
An active stream with stalled callbacks also keeps the 20 ms timer running.

Give discarded speech a terminal outcome. Reuse the callback progress
check in [AudioEngine.wait](../tuney/audio/engine.py#L267) for a stalled stream.
Test a discarded request with healthy callbacks separately from a frozen
callback clock. Both cases should return control and explain the failure.

### 12. One failed speech notification can strand every later request

[PreparedSpeech](../tuney/audio/player.py#L28) and
[thread entry](../tuney/app/runnable.py#L10)

The worker reference is cleared only on normal idle exit. If the ready
callback raises, for example during Qt teardown, the thread exits with
the reference still set. Later requests queue up without starting a worker.
Retire the worker under the lock on exceptional exit and account for work
submitted during teardown. Make one callback raise and ensure the next
request completes or receives an explicit failure.

### 13. Export cancellation has no final deadline in the GUI

[ExportJob.poll and close](../tuney/app/export_job.py#L95)

Polling kills a slow worker once and clears the deadline. A process that
still reports alive keeps returning false forever. Only synchronous close
has a post-kill timeout. Also, a broken progress pipe can raise OSError
before the cleanup block, particularly if termination interrupts a send.

Apply the post-kill deadline to polling, surface a terminal error and
retain ownership until the child can be reaped. Skip cancelled progress
reads and handle a broken connection. Extend the stubborn process case in
[the export tests](../test/test_export_job.py) past the second deadline.

### 14. Speech rendering can exhaust mappings and temporary disk space

[Speech preparation](../tuney/audio/speech.py#L91) and
[resampling](../tuney/audio/speech.py#L196)

Every phrase creates a separate float64 memory map. All remain referenced
until playback is released, even though conversion uses bounded blocks.
One hour of mono speech at 48 kHz takes about 1.38 GB before headers.
Many short phrases also increase the mapping count. On a later render
failure, cleanup can run while earlier files are still mapped, a Windows
file removal risk.

Measure peak mappings and scratch usage with many short phrases. Release
maps before removing scratch files on failure and cancellation. Consider
one backing file with segment offsets if mapping count is the limiting cost.

## Persistence, editing and pitch

### 15. A paused take can resume with incompatible audio

[Resume](../tuney/app/audio_recorder.py#L53) and
[WAV append](../tuney/audio/output_file.py#L27)

Append seeks to the end without checking the new stream against the
header. Resuming a 48 kHz file at 44.1 kHz changes the pitch and duration
of the appended audio. A channel change can fail in the writer. Validate
both before accepting blocks and keep the original take available to save.

### 16. Quitting can leave an unsaved take in a temporary directory

[Take creation](../tuney/app/audio_recorder.py#L55) and
[window shutdown](../tuney/ui/main_window.py#L273)

An unsaved take lives under a random WAV name. Closing the player finalizes
the writer but provides no way to recover that path on restart. Repeated
sessions can leave large files. Offer Save, Discard or Cancel on exit for
both paused and active takes. A failed save must keep the window open.

### 17. Swap with autosave drops part of the saved session

[Swap](../tuney/ui/file_commands.py#L244) and
[startup restoration](../tuney/presets/autosave.py#L51)

Startup decodes loop and window data separately. Swap feeds the entire
file through the application model and never applies those two sections
before replacing the saved file. Share the decoding step. Swap twice with
distinct loop ranges and geometry and verify both sessions round-trip.

### 18. Invalid clipboard text destroys redo history

[Paste into state](../tuney/ui/file_commands.py#L185) and
[history checkpoint](../tuney/ui/history.py#L105)

Undo an edit, then paste malformed TOML or JSON. The checkpoint clears
redo before parsing fails. Validate the candidate first and commit the
history entry only on success. A rejected paste should leave both stacks
and the visible state unchanged.

### 19. Case-insensitive custom alphabets can map nothing

[Mapper](../tuney/mapper/mapper.py#L120)

With alphabet `ABC` and case sensitivity off, lookup lowercases both A
and a to a key absent from the table. Normalize the table and lookup
consistently. Define the collision behavior for `Aa` and test it explicitly.

### 20. Nearest-note search can run forever on a valid table

[Search](../tuney/scale/nearest_note.py#L6) and
[table wrapping](../tuney/scale/tuning.py#L129)

The exponential search requires an increasing, unbounded pitch function.
A one-entry table returning 440 Hz never brackets 450 Hz. An exact match
at index zero returns `(0, 0)` because only interior midpoints are tested.
Only [scale tests](../test/test_scale.py#L150) call this helper in the
repository. Confirm its public use before retaining it. For finite tables
search one period and define out-of-range behavior. Check endpoints before
bisecting monotonic sources.

### 21. Default computed tuning can play but cannot be exported

[Export availability](../tuney/ui/tuning_files.py#L85) and
[panel selection](../tuney/ui/control_panel_visibility.py#L88)

An unset type means computed for playback and display. Export groups it
with unsupported tables. Use the same effective source selection throughout
and compare an unset type with an explicitly computed one using identical
data. Keep export disabled when the selected source is empty.

## Performance and maintainability

22. **Replay can flood the GUI.** [Delivery](../tuney/app/key_recorder.py#L123)
    schedules each event separately through [Qt](../tuney/ui/main_window.py#L162).
    A burst of simultaneous events can outpace dispatch. Stop invalidates
    queued callbacks only when they execute. Each press also rebuilds and
    redisplays the whole prefix, making total text work quadratic. Drain
    bounded batches in order and append the new text once per batch. Measure
    pending callbacks and Stop latency on a long zero-gap passage.

23. **Undo retains repeated copies of the performance.**
    [History](../tuney/ui/history.py#L100) retains full settings snapshots
    including [serialized presses](../tuney/app/app_state.py#L164).
    Repeated settings changes with a long score multiply memory use. Share
    unchanged event data between snapshots, preserve the existing text
    deltas and measure retained memory after a sequence of tempo edits.

24. **Loop restart constructs two timelines.**
    [Completion](../tuney/app/key_recorder.py#L215) builds a timeline to
    check for events. Replay immediately builds another. Randomized timing
    can make the check and performance disagree. Build once per iteration
    and use that list for both decisions.

25. **State replacement duplicates resource handling.**
    [apply_preset and restore_data](../tuney/app/app_state.py#L136) repeat
    validation, player shutdown, field assignment, cache eviction and MIDI
    updates. Share the application of validated state. Keep the preset's
    explicit preservation of current text. Exercise both paths for issues
    4 and 8.

26. **Preset discovery repeats the same directory scan logic.**
    [preset_names](../tuney/presets/preset.py#L43) duplicates
    [_preset_names](../tuney/presets/preset.py#L215). Membership in a
    growing list is quadratic. Use one filtered iterator and ordered
    deduplication with `dict.fromkeys`. Preserve sorted user entries before
    built-ins and exclude section files consistently.

27. **Control construction owns application behavior.**
    [control_panel.py](../tuney/ui/control_panel.py) combines widget layout,
    option dispatch, validation, undo, cache invalidation and speech
    preparation in over 1,200 lines. Issue 5 shows how those policies drift.
    Keep widget binding here and route model changes through the existing
    application and history operations. Avoid splitting by line count alone.

28. **Names obscure what is stored.** In
    [Mapper](../tuney/mapper/mapper.py#L26), `alphabet_` means the effective
    alphabet including defaults. Prefer `effective_alphabet`. The nested
    `char_to_number` computes a pitch from an index, ignores its character
    argument and shares a name with the lookup dictionary. Use
    `note_for_index` and drop the unused argument. In
    [AudioRecorder](../tuney/app/audio_recorder.py#L18), `started` remains
    true while paused and really means the file can be appended to.

29. **Check obsolete helpers before maintaining them.** No production
    caller was found for [Loop](../tuney/app/runnable.py#L56). Check for
    external users before removing it. In [transport](../tuney/ui/transport.py),
    `_ready_state` always returns `State.ready`. Use the constant directly
    so readers do not have to look for a state-dependent rule.

## User documentation

30. [The signal diagram](../doc/using-tuney.md#L125) implies that tuning
    frequencies feed ordinary MIDI notes. Show separate audio and MIDI
    paths. Explain that a receiving synth needs compatible tuning support
    and a configured dump to reproduce a custom tuning from note numbers.

31. [The command-line guide](../doc/using-tuney.md#L112) promises every
    musical setting in both interfaces. The GUI has a [playback volume
    dial](../tuney/ui/layout.py#L403), but [master_gain](../tuney/audio/sound.py#L50)
    is suppressed from CLI options. Distinguish it from audio gain and
    point users to configuration files for settings without a flag.

32. [The octave ratio help](../tuney/scale/tuning.py#L36) describes a
    linear frequency mode the model does not expose. Replace it with
    “Frequency multiplier per octave. A value of 2 doubles the frequency.”

33. [The documentation home](../doc/index.md) explains API generation
    without directing users to [the guide](../doc/using-tuney.md). Lead
    with playing text, recording and exporting. In the
    [release instructions](../doc/using-tuney.md#L174), keep the instruction
    to close older versions and omit the PID-file and lock implementation.

## Additional work beyond the prompt

None.
