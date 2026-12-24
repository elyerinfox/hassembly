# The YAML it writes

`hassembly synth` writes each automation to its `filepath` under the `-o` directory (default `hass.out`). Copying the files to
Home Assistant and reloading automations is left to you.

Load the directory your filepaths are in from `configuration.yaml`:

```yaml
automation: !include_dir_list automations/
```

This replaces `automation: !include automations.yaml`. To keep making other automations in the Home Assistant UI, which
only edits `automations.yaml`, load both under different labels, and take the ported ones out of `automations.yaml` so
that none is loaded twice:

```yaml
automation: !include automations.yaml
automation python: !include_dir_list automations/
```

When an automation is renamed or removed, the next `synth` deletes its old file from the directories it still writes to.
It only deletes or overwrites files that carry its own header. If nothing is written to a directory any more, what is
left there is listed rather than deleted, because it could belong to someone else's app: delete it yourself.

When a file was changed by something other than `synth`, the next `synth` stops and shows the difference. Each automation can
choose to [overwrite or keep](writing-automations.md#lifecycle) such changes instead.

`synth --single-file automations.yaml` writes one file with all automations instead.

To check or change every automation in one place, give the app an object with a `visit(automation)` method:
`app.add_aspect(...)` runs it on each of them before anything is written.

## Secrets

`Secret("name")` renders `!secret name`, wherever a value is accepted: `on.webhook(Secret("door_webhook"))`.
