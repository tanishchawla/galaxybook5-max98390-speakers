#!/usr/bin/env python3
"""Extract model-9 tables from the exact user-supplied ADI 1.0.0.92 binary.

Writes the M98W v1 format consumed by the supplied installed Linux driver.
Does not install anything or change hardware. Standard library only.
"""
import argparse
import hashlib
from pathlib import Path
import struct

SOURCE_SHA256 = 'f855205a222e13518d019d14038054de56eb03cddccc66dd31bfebe783bc2a15'

def extract(data):
    if hashlib.sha256(data).hexdigest() != SOURCE_SHA256:
        raise ValueError('Unsupported Windows driver hash; no output written.')
    pe = struct.unpack_from('<I', data, 0x3c)[0]
    section_count = struct.unpack_from('<H', data, pe + 6)[0]
    opt_size = struct.unpack_from('<H', data, pe + 20)[0]
    image_base = struct.unpack_from('<Q', data, pe + 24 + 24)[0]
    sections = []
    for i in range(section_count):
        entry = pe + 24 + opt_size + 40*i
        vs, va, raw_size, raw_pos = struct.unpack_from('<IIII', data, entry + 8)
        sections.append((va, raw_size, raw_pos))
    def offset(rva):
        for va, size, pos in sections:
            if va <= rva < va + size:
                return pos + rva - va
        raise ValueError(f'Unmapped RVA: {rva:x}')
    def table(pointer_array_rva, count, fmt):
        pointer = struct.unpack_from('<Q', data, offset(pointer_array_rva + 9*8))[0]
        pos = offset(pointer - image_base)
        step = struct.calcsize(fmt)
        return [struct.unpack_from(fmt, data, pos + i*step) for i in range(count)]
    regs = [table(rva, count, '<HH') for rva, count in
            [(0x139d0, 34), (0x13ab0, 34), (0x13b90, 16), (0x13c00, 16)]]
    dsms = [table(0x13c70, 95, '<HHI'), table(0x13d50, 40, '<HHI')]
    for amp, entries in enumerate(regs):
        assert len(set(r for r, v in entries)) == len(entries)
        assert all(0x2000 <= r <= 0x24ff and 0 <= v <= 255 for r, v in entries)
        assert dict(entries)[0x2021] == amp % 2
        assert dict(entries)[0x23e0] == (0x21 if amp < 2 else 0x20)
        coeff_bytes = {r+j for r, pad, value in dsms[amp//2] for j in range(4)}
        assert not (set(r for r, v in entries) & coeff_bytes)
    output = bytearray(struct.pack('<4sHH', b'M98W', 1, 4))
    for entries in regs:
        output += struct.pack('<H', len(entries))
        for r, v in entries:
            output += struct.pack('<HH', r, v)
    output += struct.pack('<H', len(dsms))
    for entries in dsms:
        output += struct.pack('<H', len(entries))
        assert all(pad == 0 and 0x2100 <= r <= 0x237c for r, pad, v in entries)
        for r, pad, v in entries:
            output += struct.pack('<HHI', r, pad, v)
    output += bytes([0, 0, 1, 1])
    return bytes(output)

if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('driver', type=Path)
    p.add_argument('--output', type=Path, default=Path('max98390-galaxybook.bin'))
    args = p.parse_args()
    result = extract(args.driver.read_bytes())
    if args.output.exists():
        raise SystemExit('Output already exists; choose a new output path.')
    args.output.write_bytes(result)
    print(f'{args.output}: {len(result)} bytes; SHA256 {hashlib.sha256(result).hexdigest()}')
