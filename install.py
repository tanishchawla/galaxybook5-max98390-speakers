#!/usr/bin/env python3
"""Install or remove the C1DA amplifier-table test; never rebuilds drivers."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess

EXPECTED = 'ec47b427777f68aead0255e952ac31ba82e25acf592d293c2bd6aa137dbe71e7'
DEST = Path('/usr/lib/firmware/max98390-galaxybook.bin')
CONF = Path('/etc/dracut.conf.d/max98390-c1da-windows.conf')
CONFIG = f'install_items+=" {DEST} "\n'

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--rollback', action='store_true')
    p.add_argument('--check', action='store_true')
    args = p.parse_args()
    if args.rollback:
        if args.check:
            p.error('--check and --rollback cannot be combined')
        if os.geteuid() != 0:
            raise SystemExit('Run rollback with sudo python3 install.py --rollback')
        if DEST.exists() and hashlib.sha256(DEST.read_bytes()).hexdigest() != EXPECTED:
            raise SystemExit('Firmware has changed; refusing to remove it.')
        if CONF.exists() and CONF.read_text() != CONFIG:
            raise SystemExit('Initramfs configuration has changed; refusing to remove it.')
        DEST.unlink(missing_ok=True)
        CONF.unlink(missing_ok=True)
    else:
        vendor = Path('/sys/class/dmi/id/sys_vendor').read_text().strip()
        model = Path('/sys/class/dmi/id/product_name').read_text().strip()
        if vendor != 'SAMSUNG ELECTRONICS CO., LTD.' or model != '960QHA':
            raise SystemExit('This package is restricted to Samsung 960QHA.')
        codecs = list(Path('/proc/asound').glob('card*/codec*'))
        if not any('Subsystem Id: 0x144dc1da' in f.read_text(errors='replace') for f in codecs if f.is_file()):
            raise SystemExit('Expected audio subsystem 0x144dc1da was not found.')
        parameter = Path('/sys/module/snd_hda_scodec_max98390/parameters/windows_tuning')
        if not parameter.exists() or parameter.read_text().strip() != 'Y':
            raise SystemExit('The installed Windows-table loader must be loaded and enabled.')
        source = Path(__file__).resolve().parent / DEST.name
        if hashlib.sha256(source.read_bytes()).hexdigest() != EXPECTED:
            raise SystemExit('Package firmware hash mismatch.')
        if DEST.exists() or DEST.is_symlink() or CONF.exists() or CONF.is_symlink():
            raise SystemExit('Destination already exists; refusing to overwrite existing settings.')
        for name in ['dracut', 'restorecon']:
            if not shutil.which(name):
                raise SystemExit(f'Required command is missing: {name}')
        print('Model, audio subsystem, loader and firmware hash checks passed.')
        if args.check:
            print('No changes made. Install with sudo python3 install.py')
            return
        if os.geteuid() != 0:
            raise SystemExit('Install with sudo python3 install.py')
        shutil.copyfile(source, DEST)
        DEST.chmod(0o644)
        CONF.write_text(CONFIG)
        CONF.chmod(0o644)
        subprocess.run(['restorecon', str(DEST), str(CONF)], check=True)
    subprocess.run(['dracut', '--force', '--kver', os.uname().release], check=True)
    print('Rollback complete.' if args.rollback else 'Firmware-table installation complete.')
    print('Save your work and reboot for the change to take effect.')

if __name__ == '__main__':
    try:
        main()
    except subprocess.CalledProcessError as e:
        raise SystemExit(f'Command failed: {e.cmd}. Do not reboot yet; share the error. Files may already be installed.')
