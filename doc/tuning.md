# Change the tuning

Tuney uses 440 Hz for note 69 (A4). To play the same passage with A4
at 432 Hz, change the reference frequency.

```sh
tuney --root-frequency 432 "Hello, world"
```

To change the intervals between notes, open `tuney --gui` and choose a
tuning source.

- **Computed** divides an interval into equal steps.
- **Ratios** lets you specify intervals relative to the reference pitch.
- **Table** lets you set individual frequencies in hertz.

For a Scala scale, use **File** to import the `.scl` file.
If you play through a [MIDI synthesizer](midi.md), set the tuning there too.
