#!/usr/bin/env python3
"""Repair persistent GalaxyBook speaker scaling using pactl audio events.

Pause playback. Install without sudo: python3 galaxybook-volume-guard.py
Remove this guard: python3 galaxybook-volume-guard.py --remove

Replaces the earlier ineffective WirePlumber Lua policy. Hosts the working
PipeWire filter through pw-cli and retains Samsung amplifier tables. A user service blocks on
pactl subscribe between audio changes: there is no periodic polling loop.
Remembers adjusted output volume/mute, with a 25% startup cap.
Maintains original speaker volume at 100% only while adjusted output is DEFAULT.
Direct speaker selection remains independently adjustable after startup.
Removal stops the adjusted output and restores original speakers at 30%.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

TARGET = 'alsa_output.pci-0000_00_1f.3-platform-skl_hda_dsp_generic.HiFi__Speaker__sink'
VIRTUAL = 'galaxybook_speakers_scaled'
UNIT = 'galaxybook-volume-guard.service'
HOME = Path.home()
CONFIG = Path(os.environ.get('XDG_CONFIG_HOME', str(HOME / '.config')))
DATA = Path(os.environ.get('XDG_DATA_HOME', str(HOME / '.local/share')))
STATE = Path(os.environ.get('XDG_STATE_HOME', str(HOME / '.local/state'))) / 'galaxybook-volume-scaling/guard-level.json'
HELPER = HOME / '.local/libexec/galaxybook-volume-guard.py'
SERVICE = CONFIG / 'systemd/user' / UNIT
OLD = [(CONFIG / 'wireplumber/wireplumber.conf.d/92-galaxybook-speaker-unity.conf',
        'daa65cd95c052b68f9b45d2a0c36b9b43166f944afd94772be79e1199780bb69'),
       (DATA / 'wireplumber/scripts/galaxybook-speaker-unity.lua',
        '0f36ec03f7cb7bcf48f5043f3caa0bb089c9dcb84d991f56f29d581aaf370638')]
MARKER = '# Managed by GalaxyBook volume guard v1\n'
VERSION = 3
FILTER_CONF = CONFIG / 'pipewire/pipewire.conf.d/91-galaxybook-speaker-volume.conf'
FILTER_BACKUP = FILTER_CONF.with_suffix('.conf.disabled')

def run(*args):
    return subprocess.check_output(args, text=True, timeout=8).strip()

def sinks():
    return {s['name']: s for s in json.loads(run('pactl', '--format=json', 'list', 'sinks'))}

def level(sink):
    return {'volumes': [int(v['value']) for v in sink['volume'].values()],
            'mute': bool(sink['mute'])}

def save_level(value):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix('.tmp')
    tmp.write_text(json.dumps(value) + '\n')
    tmp.replace(STATE)

class Guard:
    def __init__(self):
        self.seen_virtual = None
        self.physical_id = None
        self.virtual_id = None
        self.pin_active = False
        self.startup_until = time.monotonic() + 20
        self.host = None
        self.remembered = json.loads(STATE.read_text()) if STATE.exists() else {'volumes': [16384, 16384], 'mute': False}

    def ensure_filter(self):
        if self.host is not None and self.host.poll() is None:
            return
        if self.host is not None:
            self.host.stdin.close()
        source = FILTER_BACKUP if FILTER_BACKUP.exists() else FILTER_CONF
        module = json.loads(source.read_text())['context.modules'][0]
        if module['name'] != 'libpipewire-module-filter-chain':
            raise RuntimeError('Unexpected filter module name.')
        if module['args']['capture.props']['node.name'] != VIRTUAL:
            raise RuntimeError('Unexpected filter output name.')
        self.host = subprocess.Popen(['pw-cli'], stdin=subprocess.PIPE,
                                     text=True, bufsize=1,
                                     env=dict(os.environ, PIPEWIRE_DEBUG='2', LC_ALL='C'))
        self.host.stdin.write('load-module ' + module['name'] + ' '
                             + json.dumps(module['args']) + '\n')
        self.host.stdin.flush()
        print('Loading adjusted output through the verified pw-cli client method.', flush=True)

    def close(self):
        if self.host is not None:
            if self.host.poll() is None:
                self.host.terminate()
            self.host.wait(timeout=5)
            self.host.stdin.close()

    def sync(self, event_id=None):
        current = sinks()
        raw = current.get(TARGET)
        virtual = current.get(VIRTUAL)
        selected = run('pactl', 'get-default-sink')
        self.physical_id = raw['index'] if raw else None
        self.virtual_id = virtual['index'] if virtual else None
        if virtual is None:
            if raw and self.pin_active:
                run('pactl', 'set-sink-volume', TARGET, '30%')
            self.pin_active = False
            self.seen_virtual = None
            if raw:
                self.ensure_filter()
            return
        token = (virtual['index'], str(virtual.get('properties', {}).get('object.serial', '')))
        if token != self.seen_virtual:
            # A saved 100% setting must never become the next startup level.
            self.remembered['volumes'] = [min(v, 16384) for v in self.remembered['volumes']]
            save_level(self.remembered)
            run('pactl', 'set-sink-volume', VIRTUAL, *map(str, self.remembered['volumes']))
            run('pactl', 'set-sink-mute', VIRTUAL, '1' if self.remembered['mute'] else '0')
            self.seen_virtual = token
            self.startup_until = time.monotonic() + 20
            print('Restored adjusted speaker volume/mute, capped at 25% for startup.', flush=True)
        elif event_id is None or event_id == self.virtual_id:
            actual = level(virtual)
            if actual != self.remembered:
                save_level(actual)
                self.remembered = actual
        # Boot route/default restoration may arrive after the filter appears.
        # During startup only, redirect the original speaker default to the
        # adjusted output. Never override a headphone/Bluetooth/HDMI default.
        if selected == TARGET and time.monotonic() < self.startup_until:
            run('pactl', 'set-sink-volume', TARGET, '30%')
            run('pactl', 'set-sink-volume', VIRTUAL, *map(str, [min(v, 16384) for v in self.remembered['volumes']]))
            run('pactl', 'set-default-sink', VIRTUAL)
            selected = VIRTUAL
            raw = sinks().get(TARGET)
        if selected != VIRTUAL:
            if raw and self.pin_active:
                run('pactl', 'set-sink-volume', TARGET, '30%')
            self.pin_active = False
            return
        self.pin_active = True
        if raw and (selected == VIRTUAL) and any(abs(v['value'] - 65536) > 1 for v in raw['volume'].values()):
            run('pactl', 'set-sink-volume', TARGET, '100%')
            print('Restored physical speakers to 100%.', flush=True)

def watch():
    env = dict(os.environ, LC_ALL='C')
    # Subscribe before reading initial state, so changes during startup are queued.
    with subprocess.Popen(['pactl', 'subscribe'], stdout=subprocess.PIPE,
                          text=True, env=env, bufsize=1) as subscriber:
        try:
            guard = Guard()
            guard.sync()
            for line in subscriber.stdout:
                if re.search(r"Event '(new|change)' on server", line):
                    guard.sync()
                    continue
                match = re.search(r"Event '(new|change|remove)' on sink #(\d+)", line)
                if not match:
                    continue
                kind, event_id = match.group(1), int(match.group(2))
                if kind != 'change' or event_id in (guard.physical_id, guard.virtual_id):
                    guard.sync(event_id)
        finally:
            subscriber.terminate()
            subscriber.wait(timeout=5)
            if 'guard' in locals():
                guard.close()
    raise RuntimeError('Audio subscription closed; systemd will reconnect.')

def unit_text():
    exe = json.dumps(sys.executable.replace('%', '%%'))
    helper = json.dumps(str(HELPER).replace('%', '%%'))
    return MARKER + f'''[Unit]
Description=Keep GalaxyBook adjusted speaker volume consistent
Wants=pipewire-pulse.service wireplumber.service
After=pipewire-pulse.service wireplumber.service
StartLimitIntervalSec=0

[Service]
Type=simple
ExecStart={exe} {helper} --watch
Restart=on-failure
RestartSec=2

[Install]
WantedBy=default.target
'''

def wait_unity(max_slider=None):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        try:
            current = sinks()
            if (VIRTUAL in current and TARGET in current
                    and run('pactl', 'get-default-sink') == VIRTUAL
                    and all(abs(x['value'] - 65536) <= 1 for x in current[TARGET]['volume'].values())
                    and (max_slider is None or all(x['value'] <= max_slider + 1 for x in current[VIRTUAL]['volume'].values()))):
                return
        except (subprocess.SubprocessError, ValueError):
            pass
        time.sleep(0.25)
    raise RuntimeError('Backend did not return to 100%. Share journalctl --user -u galaxybook-volume-guard -n 40 --no-pager')

def check_existing():
    if SERVICE.exists() and not SERVICE.read_text().startswith(MARKER):
        raise RuntimeError(f'Unrecognized existing service: {SERVICE}')
    if HELPER.exists() and 'Repair persistent GalaxyBook speaker scaling using pactl audio events.' not in HELPER.read_text():
        raise RuntimeError(f'Unrecognized existing helper: {HELPER}')
    for path, digest in OLD:
        if path.exists() and hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise RuntimeError(f'Earlier policy was edited; refusing to remove it: {path}')

def install():
    if Path('/sys/class/dmi/id/product_name').read_text().strip() != '960QHA':
        raise RuntimeError('This installer targets Samsung 960QHA only.')
    if not FILTER_CONF.exists() and not FILTER_BACKUP.exists():
        raise RuntimeError('The working scaling filter configuration was not found.')
    check_existing()
    current = sinks()
    if TARGET not in current:
        raise RuntimeError('The physical speaker output must be present before installation.')
    subprocess.run(['systemctl', '--user', 'stop', UNIT], check=False)
    run('pactl', 'set-sink-volume', TARGET, '30%')
    if VIRTUAL in current:
        run('pactl', 'set-sink-volume', VIRTUAL, '25%')
        run('pactl', 'set-default-sink', VIRTUAL)
        saved = level(sinks()[VIRTUAL])
    else:
        saved = {'volumes': [16384, 16384], 'mute': current[TARGET]['mute']}
    save_level(saved)
    if FILTER_CONF.exists():
        if FILTER_BACKUP.exists() and FILTER_CONF.read_bytes() != FILTER_BACKUP.read_bytes():
            raise RuntimeError('The filter backup differs; refusing to overwrite it.')
        FILTER_CONF.replace(FILTER_BACKUP)
    SERVICE.parent.mkdir(parents=True, exist_ok=True)
    HELPER.parent.mkdir(parents=True, exist_ok=True)
    source = Path(__file__).read_bytes()
    if HELPER.resolve() != Path(__file__).resolve():
        HELPER.write_bytes(source)
    for path, _ in OLD:
        path.unlink(missing_ok=True)
    SERVICE.write_text(unit_text())
    subprocess.run(['systemctl', '--user', 'daemon-reload'], check=True)
    subprocess.run(['systemctl', '--user', 'enable', '--now', UNIT], check=True)
    subprocess.run(['systemctl', '--user', 'restart', UNIT], check=True)
    # Full restart removes any server-hosted filter; the guard creates its client-hosted filter.
    subprocess.run(['systemctl', '--user', 'restart', 'pipewire.service',
                    'pipewire-pulse.service', 'wireplumber.service'], check=True)
    wait_unity(max_slider=16384)
    run('pactl', 'set-sink-volume', TARGET, '40%')
    wait_unity()
    print('PASS: the service corrected the deliberately reproduced 40% reset.')
    subprocess.run(['systemctl', '--user', 'restart', 'pipewire.service',
                    'pipewire-pulse.service', 'wireplumber.service'], check=True)
    wait_unity(max_slider=16384)
    run('pactl', 'set-sink-volume', TARGET, '40%')
    wait_unity()
    print('PASS: audio-service restart and automatic correction afterward.')
    # Read-only endpoint checks; no direct-output full-volume test.
    assert run('pactl', 'get-default-sink') == VIRTUAL
    print('PASS: adjusted output is the default; its startup level is capped at 25%.')
    print(run('systemctl', '--user', 'is-enabled', UNIT))
    print(run('systemctl', '--user', 'is-active', UNIT))
    print(run('pactl', 'get-sink-volume', TARGET))
    print(run('pactl', 'get-default-sink'))
    print(run('pactl', 'get-sink-volume', VIRTUAL))
    print('Volume guard version 3: client-hosted filter; startup capped at 25%.')
    print('The ORIGINAL speaker output is 100% only behind the selected adjusted output.')
    print('Use GalaxyBook Speakers - Adjusted Volume normally. Reboot verification is still pending.')

def remove():
    check_existing()
    subprocess.run(['systemctl', '--user', 'disable', '--now', UNIT], check=False)
    if TARGET in sinks():
        run('pactl', 'set-sink-volume', TARGET, '30%')
        if run('pactl', 'get-default-sink') == VIRTUAL:
            run('pactl', 'set-default-sink', TARGET)
    SERVICE.unlink(missing_ok=True)
    HELPER.unlink(missing_ok=True)
    subprocess.run(['systemctl', '--user', 'daemon-reload'], check=True)
    print('Guard and its client-hosted adjusted output stopped. Original speakers restored at 30%.')
    print('Samsung amplifier tables remain. The original filter configuration is retained as .conf.disabled.')

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--watch', action='store_true')
    parser.add_argument('--remove', action='store_true')
    args = parser.parse_args()
    if os.geteuid() == 0:
        raise RuntimeError('Run without sudo as your desktop user.')
    if args.watch:
        watch()
    elif args.remove:
        remove()
    else:
        install()

if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
        print(f'Error: {error}', file=sys.stderr)
        sys.exit(1)
