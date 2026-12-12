# Connect a MIDI instrument

Connect the device and list its port names.

```sh
tuney --list-midi
```

Replace `Keyboard` with an input name to play Tuney from a MIDI keyboard.
The keyboard plays notes without adding text. Leave the input channel
on **omni** to hear all channels.

```sh
tuney --gui --midi.input.enable --midi.input.name "Keyboard"
```

Replace `Synth` with an output name to play text on a synthesizer.

```sh
tuney --midi.output.enable --midi.output.name "Synth" "Hello, world"
```

By default, Tuney mutes its own sound and sends notes on channel 1.
The synthesizer determines their pitch. For a custom tuning, add
`--midi.output.send-tuning` if the device accepts MIDI Tuning Standard
bulk dumps. Otherwise, load the same tuning on the synthesizer.
