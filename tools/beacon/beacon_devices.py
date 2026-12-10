#!/usr/bin/env python3
# Copyright © 2019-2026
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
# http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Beacon's device profiles: calibrations/devices.json names each device
Beacon has data for, the target family its cells are counted on (target=),
the part numbers it answers to, its default clock period, and its data files
(beside devices.json): routing terms fitted on routed builds (`timing`,
beacon_terms.py), the capacity of its dies or SLRs (`region`) and a learned
calibration (`learned`, beacon score).

  beacon_devices.py list               the profiles
  beacon_devices.py show <name|part>   one profile, its files resolved

A device is named by its profile name (kv260) or by a part number matching one
of its `parts` patterns (xck26-sfvc784-2LV-c).
"""
import fnmatch
import json
import os
import sys

CALIBRATIONS = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'calibrations')
FILES = ('timing', 'region', 'learned')


def registry(path=None):
    with open(path or os.path.join(CALIBRATIONS, 'devices.json')) as f:
        return json.load(f)['devices']


def find(name, path=None):
    """The profile of a device name or part number, its data files as absolute
    paths, or None."""
    devs = registry(path)
    key = name.lower()
    if key not in devs:
        hits = [k for k, d in devs.items()
                if any(fnmatch.fnmatch(key, p.lower()) for p in d.get('parts', []))]
        if len(hits) != 1:
            return None
        key = hits[0]
    d = dict(devs[key], name=key)
    base = os.path.dirname(path) if path else CALIBRATIONS
    for k in FILES:
        if d.get(k):
            d[k] = os.path.join(base, d[k])
    return d


def resolve(name, path=None):
    """find(), or exit with the known names."""
    d = find(name, path)
    if d is None:
        sys.exit(f'beacon: no device profile for {name!r}; known: '
                 + ', '.join(f'{k} ({", ".join(d.get("parts", []))})' for k, d in sorted(registry(path).items())))
    return d


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in ('list', 'show'):
        sys.exit(__doc__)
    if sys.argv[1] == 'list':
        for k, d in sorted(registry().items()):
            files = ' '.join(f'{f}={d[f]}' for f in FILES if d.get(f))
            parts = ','.join(d.get('parts', []))
            print(f'{k:8} target={d["target"]:15} period {d["period_ns"]} ns  parts {parts}  {files}')
    else:
        print(json.dumps(resolve(sys.argv[2]), indent=1))


if __name__ == '__main__':
    main()
