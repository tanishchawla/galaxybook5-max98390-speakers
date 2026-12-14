#!/usr/bin/env python3
"""Gentler volume scaling for the Samsung 960QHA internal speakers.

Pause playback and close EasyEffects before running. No sudo required.
Install: python3 galaxybook-volume-scaling.py
Remove:  python3 galaxybook-volume-scaling.py --remove

Creates a PipeWire stereo gain filter, fed by the normal desktop slider.
capture.volumes scale=cubic takes the cube root of the incoming amplitude;
feeding that to a linear gain control makes the displayed slider percentage
linear in amplitude (50% => -6.02 dB rather than -18.06 dB). At 100%, gain
remains unity. The physical speaker sink is set to 100%; use the NEW output
for ordinary volume adjustments. Headphone and microphone controls are untouched.

The filter loads at PipeWire startup. Default output/route volumes use normal
WirePlumber persistence, which must still be verified across a user reboot.
This script is statically checked; it has not been tested on the user's laptop.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

TARGET = 'alsa_output.pci-0000_00_1f.3-platform-skl_hda_dsp_generic.HiFi__Speaker__sink'
VIRTUAL = 'galaxybook_speakers_scaled'
CONFIG_DIR = Path(os.environ.get('XDG_CONFIG_HOME', str(Path.home() / '.config')))
STATE_DIR = Path(os.environ.get('XDG_STATE_HOME', str(Path.home() / '.local/state')))
CONF = CONFIG_DIR / 'pipewire/pipewire.conf.d/91-galaxybook-speaker-volume.conf'
STATE = STATE_DIR / 'galaxybook-volume-scaling/original.json'

def config():
    graph = {
        'nodes': [
            {'type': 'builtin', 'name': name, 'label': 'linear',
             'control': {'Mult': 0.25, 'Add': 0.0}}
            for name in ['left', 'right']
        ],
        'inputs': ['left:In', 'right:In'],
        'outputs': ['left:Out', 'right:Out'],
        'capture.volumes': [
            {'control': name + ':Mult', 'min': 0.0, 'max': 1.0, 'scale': 'cubic'}
            for name in ['left', 'right']
        ],
    }
    args = {
        'node.description': 'GalaxyBook Speakers - Adjusted Volume',
        'media.name': 'GalaxyBook Speaker Volume Curve',
        'audio.channels': 2,
        'audio.position': ['FL', 'FR'],
        'filter.graph': graph,
        'capture.props': {
            'node.name': VIRTUAL,
            'node.description': 'GalaxyBook Speakers - Adjusted Volume',
            'media.class': 'Audio/Sink',
            'audio.channels': 2,
            'audio.position': ['FL', 'FR'],
        },
        'playback.props': {
            'node.name': 'galaxybook_speaker_curve_playback',
            'node.passive': True,
            'target.object': TARGET,
            'node.dont-fallback': True,
            'stream.dont-remix': True,
            'stream.restore-props': False,
            'audio.channels': 2,
            'audio.position': ['FL', 'FR'],
        },
    }
    return json.dumps({'context.modules': [{
        'name': 'libpipewire-module-filter-chain', 'flags': ['nofail'], 'args': args
    }]}, indent=2) + '\n'

def run(*args):
    return subprocess.check_output(args, text=True).strip()

def sinks():
    return {item['name']: item for item in json.loads(run('pactl', '--format=json', 'list', 'sinks'))}

def restart():
    subprocess.run(['systemctl', '--user', 'restart', 'pipewire.service',
                    'pipewire-pulse.service', 'wireplumber.service'], check=True)

def wait_for(names):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        try:
            present = sinks()
            if all(n in present for n in names):
                return present
        except (subprocess.CalledProcessError, json.JSONDecodeError):
            pass
        time.sleep(0.25)
    raise RuntimeError('Expected speaker outputs did not appear. Use --remove to revert, and share the error.')

def move_streams(source, destination):
    current = sinks()
    if source not in current or destination not in current:
        return
    source_index = current[source]['index']
    for stream in json.loads(run('pactl', '--format=json', 'list', 'sink-inputs')):
        props = stream.get('properties', {})
        # Never route the filter's own output back into its input.
        if (props.get('node.name') == 'galaxybook_speaker_curve_playback'
                or props.get('media.name') == 'GalaxyBook Speaker Volume Curve'
                or props.get('application.process.binary') in ['pipewire', 'wireplumber']
                or not props.get('application.process.id')):
            continue
        if stream.get('sink') == source_index:
            subprocess.run(['pactl', 'move-sink-input', str(stream['index']), destination], check=True)

def install():
    if Path('/sys/class/dmi/id/product_name').read_text().strip() != '960QHA':
        raise RuntimeError('This script targets Samsung 960QHA only.')
    if CONF.exists() or STATE.exists():
        raise RuntimeError('Configuration or saved state already exists. Use --remove before reinstalling.')
    present = sinks()
    if TARGET not in present:
        raise RuntimeError('Internal Speaker output not found. Select the internal speakers and retry.')
    if VIRTUAL in present:
        raise RuntimeError('An output with the proposed name already exists.')
    physical = present[TARGET]
    original = {
        'default': run('pactl', 'get-default-sink'),
        'volume': [v['value'] for v in physical['volume'].values()],
        'mute': physical['mute'],
    }
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(original, indent=2) + '\n')
    CONF.parent.mkdir(parents=True, exist_ok=True)
    CONF.write_text(config())
    restart()
    wait_for([TARGET, VIRTUAL])
    # Set the quieter virtual level before raising physical output or routing.
    run('pactl', 'set-sink-volume', VIRTUAL, '25%')
    run('pactl', 'set-sink-mute', VIRTUAL, '1' if original['mute'] else '0')
    run('pactl', 'set-sink-volume', TARGET, '100%')
    run('pactl', 'set-default-sink', VIRTUAL)
    move_streams(TARGET, VIRTUAL)
    print('Installed. Output: GalaxyBook Speakers - Adjusted Volume')
    print('Initial slider level: 25%. Resume playback and test 25%, 40% and 50%.')
    print('Use this new output for volume control; the original speaker output remains at 100%.')
    print('Confirm mute and stereo operation. No reboot required.')
    print('Remove with: python3 galaxybook-volume-scaling.py --remove')

def remove():
    if not STATE.exists():
        raise RuntimeError('No saved installation state found; nothing removed.')
    if CONF.exists() and CONF.read_text() != config():
        raise RuntimeError('Configuration has been edited; refusing to delete it.')
    original = json.loads(STATE.read_text())
    # Remove the graph first; saved settings then restore to the real sink.
    CONF.unlink(missing_ok=True)
    restart()
    present = wait_for([TARGET])
    run('pactl', 'set-sink-volume', TARGET, *[str(v) for v in original['volume']])
    run('pactl', 'set-sink-mute', TARGET, '1' if original['mute'] else '0')
    run('pactl', 'set-default-sink', original['default'] if original['default'] in present else TARGET)
    STATE.unlink()
    print('Removed. Previous speaker volume, mute and default output restored. No reboot required.')

def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--remove', action='store_true')
    p.add_argument('--print-config', action='store_true', help='Print the configuration without changing anything')
    args = p.parse_args()
    if args.print_config:
        print(config(), end='')
        return
    if os.geteuid() == 0:
        raise RuntimeError('Run as your normal desktop user, without sudo.')
    for command in ['pactl', 'systemctl']:
        if not shutil.which(command):
            raise RuntimeError(f'Required command missing: {command}')
    remove() if args.remove else install()

if __name__ == '__main__':
    try:
        main()
    except (OSError, RuntimeError, subprocess.CalledProcessError, ValueError, KeyError) as e:
        print(f'Error: {e}', file=sys.stderr)
        print('If installation changed settings, run this script with --remove to revert.', file=sys.stderr)
        sys.exit(1)
