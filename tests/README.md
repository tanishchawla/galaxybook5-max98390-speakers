# Speaker power measurements

These are whole-laptop battery readings on one 960QHA. Each phase settled for 30 seconds and ran for 120 seconds. The reported difference compares the middle phase to the mean of its neighbors.

| Trial | Before | Middle | After | Difference |
|---|---:|---:|---:|---:|
| Idle, drivers attached vs detached | 7.84 W | 7.71 W detached | 7.97 W | +0.20 W attached |
| Active silence vs music at 25% | 8.16 W | 8.09 W music | 8.02 W | +0.00 W music |

The idle test restored all four drivers and playback worked. Detaching drivers does not fully cut chip power. The idle spread reached 10.44 W. Music added no measurable draw at this precision over an already active stream. Neither result establishes isolated amplifier consumption, savings over Windows or idle-to-music cost.

To repeat, unplug the charger, keep screen brightness and workload constant, and close other audio apps. Start with `python3 tests/galaxybook-speaker-playback-power-v2.py /path/to/local.m4a` at a comfortable volume. It uses FFmpeg and PulseAudio client tools. Keep reports private.

The optional `python3 tests/galaxybook-speaker-power-v1.py` requests administrator privileges and temporarily detaches the four drivers. Review its exact bus addresses before use. Skip it on any mismatch. Run the same script with `--restore` if interrupted. Verify playback afterward.

Idle pops were heard every few minutes with HDA `power_save=1` and `power_save_controller=Y`. The sampled journal showed no matching errors. The cause is unresolved. No power policy change is part of this fix.
