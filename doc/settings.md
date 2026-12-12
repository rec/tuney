# Save and reuse settings

Use a preset to change selected settings while keeping your text.
Try the built-in white-notes preset.

```sh
tuney --preset white-notes "Hello, world"
```

To make your own preset, adjust the controls in the desktop app and
save a preset from **File**. Use its name in place of `white-notes`.

To share a complete setup, save the configuration as TOML or JSON from
**File**. Load the saved file by name.

```sh
tuney --gui --config-file performance.toml
```

To resume your last session, run `tuney --gui` without text, a preset or
a configuration file. Tuney restores your text, settings and loop.
