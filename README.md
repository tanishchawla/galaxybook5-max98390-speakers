# Galaxy Book5 Pro 360 speakers on Fedora

For Samsung **960QHA** with Realtek ALC298, audio subsystem **144D:C1DA** and four MAX98390 amplifiers. [All Galaxy Book5 fixes](https://github.com/tanishchawla/galaxybook5-linux)

Three pieces solve different problems. The HDA driver brings up the amplifiers. A local extractor builds their model-specific Windows tuning. A PipeWire filter makes quiet slider positions more useful while keeping the same maximum. Install only the missing pieces.

Tested on Fedora 45 x86_64 KDE, PipeWire 1.6.11. DKMS reported `max98390-hda/1.0` installed for both `7.3.4-300.fc45.x86_64` and `7.3.6-300.fc45.x86_64`. All four amplifiers logged Windows tables on boot and reinitialization on resume. The adjusted slider returned at 25% after reboot. Occasional quiet pops at idle remain open. [Measurements and limitations](tests/README.md)

## 1. Identify the system

```bash
cat /sys/class/dmi/id/product_name
grep -Ei 'Codec:|Subsystem Id:' /proc/asound/card*/codec*
uname -r
dkms status
pactl list short sinks
```

Stop on a model or audio subsystem mismatch. Never apply another speaker design's coefficients. Keep playback paused throughout installation. Keep a known-good kernel available.

## 2. Check or install the base driver

Skip installation if the four amplifiers already work with the table loader below. If a newer kernel provides working native support, keep it. These instructions reproduce the historical out-of-tree setup.

The [pinned speaker-fix tree](https://github.com/Andycodeman/samsung-galaxy-book-linux-fixes/tree/95d85f40e078681c991f095858c36f73a18da07a/speaker-fix) matches the tested DKMS source and dkms.conf byte for byte. Credit to Andycodeman for packaging and I²C setup, Kevin Cuperus and [SOF contributors](https://github.com/thesofproject/linux/pull/5616) for the driver work. Source licenses stay upstream. Review the installer, especially its system services and machine-wide DKMS signing configuration.

```bash
sudo dnf install git gcc make dkms "kernel-devel-$(uname -r)" akmods mokutil i2c-tools dracut python3 pipewire-utils pulseaudio-utils
git clone --no-checkout https://github.com/Andycodeman/samsung-galaxy-book-linux-fixes.git build/base
git -C build/base checkout --detach 95d85f40e078681c991f095858c36f73a18da07a
less build/base/speaker-fix/install.sh
```

After reviewing, run from this repository. Follow any Secure Boot enrollment instructions on your own machine. Keep the private key local. Reboot once the install succeeds.

```bash
sudo bash build/base/speaker-fix/install.sh
```

After boot, verify that the loader says `Y` and all four addresses appear. The setup service creates additional I²C clients. Avoid manually guessing bus numbers.

```bash
cat /sys/module/snd_hda_scodec_max98390/parameters/windows_tuning
modinfo -F signer snd_hda_scodec_max98390
sudo journalctl -b -k --no-pager -g 'MAX98390|Windows amp tables'
```

## 3. Extract and install the per-amplifier tables

Use your own Windows driver backup. On Windows, `pnputil /enum-drivers` identifies the ADI amplifier package. Export its published INF with `pnputil /export-driver oemNN.inf C:\Drivers` using the actual number and an existing destination. Locate `ADIAmpDriver.sys` version 1.0.0.92 (121,120 bytes). The extractor accepts only the exact reference file hash. No Windows executables, coefficients or audio recordings are distributed.

```bash
python3 extract_tables.py /path/to/ADIAmpDriver.sys
python3 install.py --check
```

Only after both pass, run `sudo python3 install.py`. It checks the model, subsystem, loader and output digest, refuses existing targets, writes `/usr/lib/firmware/max98390-galaxybook.bin` and `/etc/dracut.conf.d/max98390-c1da-windows.conf`, then rebuilds the running kernel's initramfs. Fix any dracut error before rebooting. Check the image, reboot and check the journal.

```bash
sudo lsinitrd "/boot/initramfs-$(uname -r).img" | grep max98390-galaxybook
sudo journalctl -b -k --no-pager -g 'using Windows amp tables'
```

| Addresses | Role | Registers per amp | DSM words per amp |
|---|---|---:|---:|
| 0x38, 0x39 | Left and right woofers | 34 | 95 |
| 0x3c, 0x3d | Left and right tweeters | 16 | 40 |

Model 9 uses left/right channel order twice. The M98W v1 output reproduced the reference 1,506 bytes exactly. The Linux loader orders register and coefficient writes differently from Windows. This supplies amplifier tuning only. Dolby processing and identical Windows sound have not been established.

## 4. Adjust the volume curve

The original maximum was adequate, but the low end was too quiet. The filter targets about −6 dB at halfway versus −18 dB with the previous curve. EasyEffects was removed on the test system and is optional.

Close audio apps. Run as your desktop user. This restarts audio and can interrupt calls. For a fresh installation, generate the filter directly in the location read by guard v3. This avoids starting the old server-hosted filter. Skip the first block if you already used the original scaling script.

```bash
(
  set -euC
  dir="${XDG_CONFIG_HOME:-$HOME/.config}/pipewire/pipewire.conf.d"
  mkdir -p "$dir"
  file="$dir/91-galaxybook-speaker-volume.conf"
  test ! -e "$file"
  python3 galaxybook-volume-scaling.py --print-config > "$file.disabled"
)
```

```bash
python3 galaxybook-volume-guard.py
systemctl --user is-active galaxybook-volume-guard.service
pactl get-default-sink
pactl get-sink-volume galaxybook_speakers_scaled
```

Use **GalaxyBook Speakers - Adjusted Volume**. The physical output is at unity (100%) behind that filter. An application routed directly to it can play at full volume. Start quietly and check stereo playback, mute and headphone switching. The guard hosts the filter through `pw-cli`, listens for `pactl` events and caps startup at 25%. A previous 40% physical reset caused a second layer of attenuation. The guard corrected the reset before and after restarting audio. Repeat the checks after login and kernel upgrades. The direct configuration staging shortcut above is new.

## Undo in reverse order

Pause playback. Run `python3 galaxybook-volume-guard.py --remove` to restore physical speakers at 30%. It leaves the inactive `.conf.disabled` file. If you used the earlier full scaling installer and saved its original state, `python3 galaxybook-volume-scaling.py --remove` restores that state. Skip that step for the direct staging method.

Use `sudo python3 install.py --rollback` only for tables installed by this procedure, then reboot after dracut succeeds. To also remove the pinned base driver installed here, review and run `sudo bash build/base/speaker-fix/uninstall.sh` and reboot. Keep shared signing keys used by other DKMS modules.
