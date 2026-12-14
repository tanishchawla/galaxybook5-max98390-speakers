#!/usr/bin/env python3
"""GalaxyBook speaker IDLE-power test v1: normal / detached / restored.
Run as the desktop user, without sudo; elevation is requested automatically.
Temporarily detaches the four known MAX98390 devices, then reattaches them.
No audio is played and no driver, tuning, volume or power policy is installed.
--restore recovers devices recorded by an interrupted test.
"""
import argparse
import fcntl
import json
import math
import os
from pathlib import Path
import pwd
import signal
import statistics
import subprocess
import sys
import tempfile
import time

DRIVER = Path('/sys/bus/i2c/drivers/max98390-hda')
DEVICES = ('i2c-MAX98390:00', '2-0039', '2-003c', '2-003d')
I2C = Path('/sys/bus/i2c/devices')
STATE = Path('/run/galaxybook-speaker-power-v1-state.json')
LOCK = '/run/galaxybook-speaker-power-v1.lock'
HARDWARE_SINK = 'alsa_output.pci-0000_00_1f.3-platform-skl_hda_dsp_generic.HiFi__Speaker__sink'
SETTLE = 30
DURATION = 120
INTERVAL = 3


def run(args, required=True):
    p = subprocess.run(args, text=True, capture_output=True, timeout=20)
    if required and p.returncode:
        raise RuntimeError((p.stderr or p.stdout).strip()[-1400:])
    return p


def desktop(uid, args):
    account = pwd.getpwuid(uid)
    return run(['runuser', '-u', account.pw_name, '--', '/usr/bin/env',
                f'XDG_RUNTIME_DIR=/run/user/{uid}',
                f'PULSE_SERVER=unix:/run/user/{uid}/pulse/native',
                f'DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/{uid}/bus'] + args)


def sink_check(uid):
    sinks = json.loads(desktop(uid, ['pactl', '--format=json', 'list', 'sinks']).stdout)
    found = [s for s in sinks if s.get('name') == HARDWARE_SINK]
    if len(found) != 1 or found[0].get('state') != 'SUSPENDED':
        raise RuntimeError('Speaker hardware is not SUSPENDED. Close audio apps and retry; no result is valid during playback.')


def batteries():
    result = []
    for p in Path('/sys/class/power_supply').glob('*'):
        try:
            if (p / 'type').read_text().strip() == 'Battery':
                result.append(p)
        except OSError:
            continue
    return result


def watts(current_ua, voltage_uv):
    return abs(current_ua) * voltage_uv / 1_000_000_000_000


def sample(battery):
    if (battery / 'status').read_text().strip() != 'Discharging':
        raise RuntimeError('Battery is no longer discharging; test aborted.')
    for p in Path('/sys/class/power_supply').glob('*'):
        if (p / 'online').exists() and (p / 'online').read_text().strip() == '1':
            raise RuntimeError('External power detected; test aborted.')
    capacity = int((battery / 'capacity').read_text())
    if capacity < 20:
        raise RuntimeError('Battery below 20%; test aborted.')
    current = int((battery / 'current_now').read_text())
    voltage = int((battery / 'voltage_now').read_text())
    if voltage <= 0:
        raise RuntimeError('Invalid battery voltage.')
    return {'seconds': time.monotonic(), 'current_uA': current,
            'voltage_uV': voltage, 'power_W': watts(current, voltage), 'capacity': capacity}


def brightness():
    values = {}
    for p in Path('/sys/class/backlight').glob('*'):
        for name in ('brightness', 'actual_brightness', 'bl_power'):
            try:
                values[str(p / name)] = (p / name).read_text().strip()
            except OSError:
                pass
    return values


def binding(name):
    p = I2C / name
    if not p.exists():
        raise RuntimeError('Expected I2C device missing: '+name)
    link = p / 'driver'
    if not link.is_symlink():
        return None
    target = link.resolve()
    if target != DRIVER:
        raise RuntimeError('Unexpected driver for '+name+': '+str(target))
    return target


def save_state():
    if STATE.exists():
        raise RuntimeError('An interrupted test record exists. Run this script with --restore first.')
    fd = os.open(STATE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as f:
        json.dump({'version': 1, 'driver': str(DRIVER), 'devices': list(DEVICES)}, f)


def restore():
    if not STATE.exists():
        print('No interrupted amplifier test to restore.', flush=True)
        return
    record = json.loads(STATE.read_text())
    if record != {'version': 1, 'driver': str(DRIVER), 'devices': list(DEVICES)}:
        raise RuntimeError('Unrecognized recovery record; stopped.')
    errors = []
    for name in DEVICES:
        try:
            if binding(name) is None:
                (DRIVER / 'bind').write_text(name)
            if binding(name) != DRIVER:
                raise RuntimeError('Device did not reattach')
        except (OSError, RuntimeError) as e:
            errors.append(name+': '+str(e))
    if errors:
        raise RuntimeError('RESTORATION INCOMPLETE: '+'; '.join(errors))
    STATE.unlink()
    print('RESTORED: all four amplifier drivers attached.', flush=True)


def detach():
    # Recovery record is in place before the first change; only these four
    # known devices are touched. remove() requests AMP_EN=0x80 in this driver.
    save_state()
    for name in DEVICES:
        if binding(name) != DRIVER:
            raise RuntimeError('Amplifier is not attached: '+name)
        (DRIVER / 'unbind').write_text(name)
        if binding(name) is not None:
            raise RuntimeError('Amplifier did not detach: '+name)
    print('DETACHED: four amplifier drivers; this is not a complete chip power cut.', flush=True)


def check_environment(uid, battery, original_brightness, detached):
    row = sample(battery)
    if brightness() != original_brightness:
        raise RuntimeError('Display brightness/power changed; test aborted to avoid misleading results.')
    for name in DEVICES:
        if (binding(name) is None) != detached:
            raise RuntimeError('Amplifier binding changed unexpectedly; test aborted.')
    return row


def phase(label, uid, battery, original_brightness, detached=False):
    print(f'\n{label}: settling {SETTLE}s, then measuring {DURATION}s. Leave the laptop idle.', flush=True)
    for _ in range(0, SETTLE, INTERVAL):
        check_environment(uid, battery, original_brightness, detached)
        sink_check(uid)
        time.sleep(INTERVAL)
    rows = []
    start = time.monotonic()
    next_check = start
    next_progress = start + 30
    while True:
        row = check_environment(uid, battery, original_brightness, detached)
        elapsed = row['seconds'] - start
        row['elapsed'] = elapsed
        rows.append(row)
        if row['seconds'] >= next_check:
            sink_check(uid)
            next_check = row['seconds'] + 15
        if row['seconds'] >= next_progress:
            print(f'  {min(int(elapsed), DURATION)}/{DURATION}s; latest whole-laptop draw {row["power_W"]:.2f} W', flush=True)
            next_progress = row['seconds'] + 30
        if elapsed >= DURATION:
            break
        time.sleep(min(INTERVAL, DURATION - elapsed))
    summary = summarise(rows)
    print(f'  Time-weighted mean: {summary["mean_W"]:.2f} W; sample spread {summary["min_W"]:.2f}–{summary["max_W"]:.2f} W', flush=True)
    return {'label': label, 'summary': summary, 'samples': rows}


def summarise(rows):
    elapsed = rows[-1]['seconds'] - rows[0]['seconds']
    if elapsed <= 0:
        raise RuntimeError('Insufficient samples.')
    area = math.fsum((b['seconds'] - a['seconds']) * (a['power_W'] + b['power_W']) / 2
                     for a, b in zip(rows, rows[1:]))
    values = [x['power_W'] for x in rows]
    return {'duration_s': elapsed, 'mean_W': area / elapsed,
            'median_W': statistics.median(values), 'min_W': min(values), 'max_W': max(values),
            'unique_current_readings': len({x['current_uA'] for x in rows})}


def report_result(phases):
    a, b, c = [p['summary']['mean_W'] for p in phases]
    drift = abs(a-c)
    baseline = (a+c)/2
    return {'normal_before_W': a, 'drivers_detached_W': b, 'normal_after_W': c,
            'estimated_idle_difference_W': baseline-b, 'baseline_drift_W': drift,
            'baseline_drift_flag': drift > max(0.5, baseline*0.10),
            'interpretation': 'Whole-laptop difference from temporary amplifier-driver detachment; not isolated speaker playback power or proof of complete amplifier power-off.'}


def write_report(data, uid):
    fd, name = tempfile.mkstemp(prefix='galaxybook-speaker-power-v1-', suffix='.json', dir='/var/tmp')
    with os.fdopen(fd, 'w') as f:
        json.dump(data, f, indent=2)
        f.write('\n')
    os.chown(name, uid, pwd.getpwuid(uid).pw_gid)
    return name


def test(uid):
    if Path('/sys/class/dmi/id/product_name').read_text().strip() != '960QHA':
        raise RuntimeError('This test targets the verified Samsung 960QHA setup only.')
    if STATE.exists():
        raise RuntimeError('An interrupted test record exists. Use --restore before another run.')
    if len(batteries()) != 1:
        raise RuntimeError('Expected one battery; automatic multi-battery measurement is not supported.')
    battery = batteries()[0]
    sample(battery)
    sink_check(uid)
    for name in DEVICES:
        if binding(name) != DRIVER:
            raise RuntimeError('Expected all four amplifier drivers attached before testing.')
    screen = brightness()
    data = {'version': 1, 'kernel': os.uname().release, 'battery': battery.name,
            'method': '3s current/voltage sampling, 30s settling + 120s per phase, idle A/B/A',
            'brightness': screen, 'phases': [], 'complete': False}
    error = None
    try:
        data['phases'].append(phase('A1 — normal idle', uid, battery, screen))
        detach()
        data['phases'].append(phase('B — amplifier drivers detached, idle', uid, battery, screen, True))
        restore()
        data['phases'].append(phase('A2 — restored normal idle', uid, battery, screen))
        data['result'] = report_result(data['phases'])
        data['complete'] = True
    except (Exception, KeyboardInterrupt) as e:
        error = str(e) or type(e).__name__
        data['error'] = error
    finally:
        # Shield restoration against another ordinary Ctrl+C/termination.
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        try:
            if STATE.exists():
                restore()
        except Exception as e:
            data['restoration_error'] = str(e)
            error = 'RESTORATION INCOMPLETE: '+str(e)
        print('\nReport:', write_report(data, uid), flush=True)
    if error:
        raise RuntimeError(error+'\nIf restoration is incomplete, run this script with --restore.')
    result = data['result']
    print('\nWHOLE-LAPTOP IDLE COMPARISON', flush=True)
    for label, key in [('Normal before', 'normal_before_W'), ('Drivers detached', 'drivers_detached_W'),
                       ('Normal after', 'normal_after_W')]:
        print(f'{label}: {result[key]:.2f} W', flush=True)
    print(f'Estimated idle difference: {result["estimated_idle_difference_W"]:+.2f} W', flush=True)
    if result['baseline_drift_flag']:
        print('CAUTION: before/after baseline drifted; treat the difference as inconclusive.', flush=True)
    print('This is an estimate, not a statistical confidence interval. Keep the JSON for review.', flush=True)
    print('No configuration changes installed. Check normal speaker playback now.', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--restore', action='store_true')
    parser.add_argument('--uid', type=int, help=argparse.SUPPRESS)
    parser.add_argument('--inside', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    uid = args.uid if args.uid is not None else os.getuid()
    if os.geteuid() != 0:
        extra = ['--restore'] if args.restore else []
        raise SystemExit(subprocess.call(['sudo', '/usr/bin/python3', str(Path(__file__).resolve()),
                                         '--uid', str(os.getuid())] + extra))
    if uid < 1000:
        raise RuntimeError('Run from your desktop user account, without sudo.')
    pwd.getpwuid(uid)
    if not args.inside and not args.restore:
        raise SystemExit(subprocess.call(['systemd-inhibit', '--what=sleep', '--mode=block',
            '--why=GalaxyBook speaker idle-power measurement', '/usr/bin/python3',
            str(Path(__file__).resolve()), '--uid', str(uid), '--inside']))
    def interrupted(signum, frame):
        raise KeyboardInterrupt('Interrupted; restoring amplifier drivers.')
    signal.signal(signal.SIGINT, interrupted)
    signal.signal(signal.SIGTERM, interrupted)
    with open(LOCK, 'a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('Another speaker-power test/recovery is running.')
        if args.restore:
            restore()
        else:
            test(uid)


if __name__ == '__main__':
    try:
        main()
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as e:
        print('STOPPED:', e, file=sys.stderr)
        raise SystemExit(1)
