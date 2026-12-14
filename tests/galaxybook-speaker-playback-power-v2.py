#!/usr/bin/env python3
"""Speaker playback power test v2: active silence / local music / active silence.
Run WITHOUT sudo. Keeps sink volumes and all driver bindings unchanged.
Uses the existing GalaxyBook adjusted speaker output. No installed changes.
"""
import argparse
import fcntl
import json
import math
import os
from pathlib import Path
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import time
import wave

VIRTUAL = 'galaxybook_speakers_scaled'
HARDWARE = 'alsa_output.pci-0000_00_1f.3-platform-skl_hda_dsp_generic.HiFi__Speaker__sink'
SETTLE = 30
DURATION = 120
INTERVAL = 3
TAG = 'GalaxyBookSpeakerPowerV2-' + str(os.getpid())


def run(args, timeout=30):
    p = subprocess.run(args, text=True, capture_output=True, timeout=timeout)
    if p.returncode:
        raise RuntimeError((p.stderr or p.stdout).strip()[-1800:])
    return p


def pulse(kind):
    return json.loads(run(['pactl', '--format=json', 'list', kind]).stdout)


def audio_snapshot():
    sinks = {s['name']: s for s in pulse('sinks')}
    missing = [name for name in (VIRTUAL, HARDWARE) if name not in sinks]
    if missing:
        raise RuntimeError('Required speaker output missing: '+', '.join(missing))
    return {name: {'index': sinks[name]['index'], 'mute': sinks[name]['mute'],
                   'volumes': {k: v['value'] for k, v in sinks[name]['volume'].items()}}
            for name in (VIRTUAL, HARDWARE)}


def validate_audio(snapshot, player=None):
    if audio_snapshot() != snapshot:
        raise RuntimeError('Speaker route, mute or volume changed; stopping this comparison.')
    streams = pulse('sink-inputs')
    own = []
    for s in streams:
        if s.get('properties', {}).get('media.name') == TAG:
            own.append(s)
        elif (s.get('properties', {}).get('node.name') == 'galaxybook_speaker_curve_playback'
              and str(s.get('sink')) == str(snapshot[HARDWARE]['index'])):
            continue  # Existing adjusted-volume filter's internal playback stream.
        elif not s.get('corked', False):
            raise RuntimeError('Another active audio stream appeared. Close other audio apps and retry.')
    if player is not None:
        if player.poll() is not None:
            raise RuntimeError('Test playback ended unexpectedly.')
        if len(own) != 1 or str(own[0]['sink']) != str(snapshot[VIRTUAL]['index']):
            raise RuntimeError('Test playback is not routed through GalaxyBook adjusted speakers.')
        if own[0].get('mute') or own[0].get('corked'):
            raise RuntimeError('Test stream is muted or paused.')
        if any(v['value'] != 65536 for v in own[0]['volume'].values()):
            raise RuntimeError('Test application volume is not unity; comparison stopped.')
        states = {s['name']: s['state'] for s in pulse('sinks')}
        if states[HARDWARE] != 'RUNNING':
            raise RuntimeError('Speaker hardware is not RUNNING during the active-stream test.')


def stop_player(player):
    if player is not None and player.poll() is None:
        player.terminate()
        try:
            player.wait(timeout=5)
        except subprocess.TimeoutExpired:
            player.kill()
            player.wait(timeout=5)


def make_audio(song, folder):
    length = SETTLE + DURATION + 45
    music = folder / 'music.wav'
    silence = folder / 'silence.wav'
    print('Decoding local music BEFORE measurement (no playback yet)...', flush=True)
    run(['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error', '-y',
         '-stream_loop', '-1', '-i', str(song), '-map', '0:a:0',
         '-t', str(length), '-vn', '-sn', '-dn', '-ac', '2', '-ar', '48000',
         '-c:a', 'pcm_s16le', str(music)], timeout=180)
    with wave.open(str(music), 'rb') as w:
        if (w.getnchannels(), w.getsampwidth(), w.getframerate()) != (2, 2, 48000):
            raise RuntimeError('Unexpected decoded music format.')
        if w.getnframes() < (SETTLE+DURATION+15)*48000:
            raise RuntimeError('Decoded test segment is too short.')
        has_signal = False
        while True:
            chunk = w.readframes(48000)
            if not chunk:
                break
            if any(chunk):
                has_signal = True
        if not has_signal:
            raise RuntimeError('Decoded music contains only silence.')
    with wave.open(str(silence), 'wb') as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(48000)
        block = bytes(48000*2*2)
        for _ in range(length):
            w.writeframesraw(block)
    return silence, music


def check_environment(battery, screen):
    row = sample(battery)
    if brightness() != screen:
        raise RuntimeError('Screen brightness/power changed; comparison stopped.')
    return row


def phase(label, wav, folder, battery, screen, snapshot):
    print(f'\n{label}: {SETTLE}s settling + {DURATION}s measuring.', flush=True)
    player = None
    log_path = folder / 'paplay.log'
    with log_path.open('w+') as log:
        try:
            validate_audio(snapshot)
            player = subprocess.Popen(['paplay', '--device='+VIRTUAL,
                '--volume=65536', '--client-name='+TAG, '--stream-name='+TAG,
                str(wav)], stdout=subprocess.DEVNULL, stderr=log)
            deadline = time.monotonic() + 10
            while True:
                if player.poll() is not None:
                    log.seek(0)
                    raise RuntimeError('paplay failed: '+log.read()[-1800:])
                own = [s for s in pulse('sink-inputs')
                       if s.get('properties', {}).get('media.name') == TAG]
                if own:
                    break
                if time.monotonic() >= deadline:
                    raise RuntimeError('Test stream did not appear.')
                time.sleep(0.2)
            for _ in range(0, SETTLE, INTERVAL):
                check_environment(battery, screen)
                validate_audio(snapshot, player)
                time.sleep(INTERVAL)
            start = time.monotonic()
            progress = start+30
            route_check = start
            rows = []
            while True:
                row = check_environment(battery, screen)
                row['elapsed'] = row['seconds']-start
                rows.append(row)
                if player.poll() is not None:
                    raise RuntimeError('Test playback ended unexpectedly.')
                if row['seconds'] >= route_check:
                    validate_audio(snapshot, player)
                    route_check = row['seconds']+15
                if row['seconds'] >= progress:
                    print(f'  {min(int(row["elapsed"]), DURATION)}/{DURATION}s; latest {row["power_W"]:.2f} W', flush=True)
                    progress = row['seconds']+30
                if row['elapsed'] >= DURATION:
                    break
                time.sleep(min(INTERVAL, DURATION-row['elapsed']))
            summary = summarise(rows)
            print(f'  Mean: {summary["mean_W"]:.2f} W; spread {summary["min_W"]:.2f}–{summary["max_W"]:.2f} W', flush=True)
            return {'label': label, 'summary': summary, 'samples': rows}
        finally:
            stop_player(player)


def analyse(phases):
    a, b, c = [x['summary']['mean_W'] for x in phases]
    baseline = (a+c)/2
    return {'silence_before_W': a, 'music_W': b, 'silence_after_W': c,
            'increment_over_active_silence_W': b-baseline,
            'silence_baseline_drift_W': abs(a-c),
            'drift_flag': abs(a-c) > max(0.5, baseline*0.1),
            'scope': 'Whole-laptop increment of this music over an active silent PCM stream at the same volume; not absolute amplifier power or comparison against Windows.'}


def test(song):
    for tool in ('ffmpeg', 'paplay', 'pactl'):
        if not shutil.which(tool):
            raise RuntimeError('Required tool missing: '+tool)
    if not song.is_file():
        raise RuntimeError('Music file not found: '+str(song))
    bs = batteries()
    if len(bs) != 1:
        raise RuntimeError('Expected one battery.')
    battery = bs[0]
    sample(battery)
    snapshot = audio_snapshot()
    for name in snapshot:
        if snapshot[name]['mute'] or not all(snapshot[name]['volumes'].values()):
            raise RuntimeError('Speakers are muted or at zero volume. Set your normal listening volume first.')
    if any(v > 65536 for v in snapshot[VIRTUAL]['volumes'].values()):
        raise RuntimeError('Adjusted output is above 100%; choose a normal listening level for this test.')
    validate_audio(snapshot)
    print('Adjusted output level:', ', '.join(f'{v/65536*100:.1f}%' for v in snapshot[VIRTUAL]['volumes'].values()), flush=True)
    print('Volume will NOT be changed. Do not adjust it during the test.', flush=True)
    data = {'version': 2, 'kernel': os.uname().release, 'music_file': str(song),
            'battery': battery.name, 'audio_settings': snapshot, 'phases': [], 'complete': False,
            'method': 'Predecoded stereo 48kHz 16-bit PCM; silence/music/silence; 30s settling + 120s measuring per phase.'}
    error = None
    try:
        with tempfile.TemporaryDirectory(prefix='galaxybook-speaker-playback-v2-') as temp:
            folder = Path(temp)
            silence, music = make_audio(song, folder)
            screen = brightness()
            data['brightness'] = screen
            for label, wav in [('S1 — active silence', silence), ('M — music at unchanged listening volume', music), ('S2 — active silence again', silence)]:
                data['phases'].append(phase(label, wav, folder, battery, screen, snapshot))
            data['result'] = analyse(data['phases'])
            data['complete'] = True
    except (Exception, KeyboardInterrupt) as e:
        error = str(e) or type(e).__name__
        data['error'] = error
    finally:
        # phase() already terminated its own player; temporary WAVs are removed.
        destination = Path.home() / 'Downloads'
        destination.mkdir(exist_ok=True)
        fd, report = tempfile.mkstemp(prefix='galaxybook-speaker-playback-v2-', suffix='.json', dir=destination)
        with os.fdopen(fd, 'w') as f:
            json.dump(data, f, indent=2)
            f.write('\n')
        print('\nReport:', report, flush=True)
        print('Test player stopped. No sink volume, driver binding or configuration changes were made.', flush=True)
    if error:
        raise RuntimeError(error)
    r = data['result']
    print('\nWHOLE-LAPTOP PLAYBACK COMPARISON', flush=True)
    for label, key in [('Active silence before', 'silence_before_W'), ('Music', 'music_W'), ('Active silence after', 'silence_after_W')]:
        print(f'{label}: {r[key]:.2f} W', flush=True)
    print(f'Music increment over active silence: {r["increment_over_active_silence_W"]:+.2f} W', flush=True)
    if r['drift_flag']:
        print('CAUTION: silent baselines drifted; the difference is inconclusive.', flush=True)
    print('This estimates added load for this track/volume, not isolated amplifier power or idle-to-playback overhead.', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('music_file', type=Path)
    parser.add_argument('--inside', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if os.geteuid() == 0:
        raise RuntimeError('Run as your desktop user, WITHOUT sudo.')
    song = args.music_file.expanduser().resolve()
    if not args.inside:
        raise SystemExit(subprocess.call(['systemd-inhibit', '--what=sleep', '--mode=block',
            '--why=GalaxyBook speaker playback-power measurement', '/usr/bin/python3',
            str(Path(__file__).resolve()), '--inside', str(song)]))
    def interrupted(*_):
        raise KeyboardInterrupt('Interrupted; stopping the test player.')
    signal.signal(signal.SIGINT, interrupted)
    signal.signal(signal.SIGTERM, interrupted)
    runtime = Path(os.environ.get('XDG_RUNTIME_DIR', '/run/user/'+str(os.getuid())))
    with (runtime / 'galaxybook-speaker-playback-v2.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('Another playback-power test is running.')
        test(song)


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


if __name__ == '__main__':
    try:
        main()
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as e:
        print('STOPPED:', e, file=sys.stderr)
        raise SystemExit(1)
