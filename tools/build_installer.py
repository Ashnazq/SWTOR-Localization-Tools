"""Build the single-file installer: poster, icon, delta and code into one .exe.

The compiler is the csc.exe that ships with Windows (.NET Framework 4), so the
result needs nothing installed on the player's machine and nothing is
downloaded to build it. The delta is rebuilt first by default, because an
installer carrying yesterday's archives would install yesterday's patch and
say it succeeded.
"""
import argparse
import hashlib
import json
import subprocess
from pathlib import Path

from PIL import Image

from context_build import ROOT
import make_installer_delta

GAME = ROOT.parent
INSTALLER = ROOT / 'installer'
POSTER = GAME / 'dfce4995-3ae1-42dc-b058-f8bbe65705d0.webp'
OUTPUT = INSTALLER / 'SWTOR_Turkce_Yama.exe'
CSC = Path(r'C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe')


def build(rebuild_delta=True, poster=POSTER, output=OUTPUT):
    INSTALLER.mkdir(parents=True, exist_ok=True)
    delta = make_installer_delta.build() if rebuild_delta else json.loads(
        (INSTALLER / 'yama.json').read_text(encoding='utf-8'))

    image = Image.open(poster).convert('RGB')
    png, icon = INSTALLER / 'afis.png', INSTALLER / 'simge.ico'
    image.save(png)
    # the icon is the poster's title block, which stays legible when small
    side = image.width
    image.crop((0, 0, side, side)).save(icon, sizes=[(256, 256), (64, 64), (48, 48), (32, 32), (16, 16)])

    command = [str(CSC), '/nologo', '/target:winexe', '/optimize+', '/platform:anycpu',
               '/codepage:65001', '/out:%s' % output, '/win32icon:%s' % icon,
               '/resource:%s,afis.png' % png,
               '/resource:%s,yama.bin' % (INSTALLER / 'yama.bin'),
               '/reference:System.dll', '/reference:System.Drawing.dll',
               '/reference:System.Windows.Forms.dll',
               str(INSTALLER / 'TurkceYamaKur.cs')]
    done = subprocess.run(command, capture_output=True, text=True)
    if done.returncode:
        raise SystemExit('csc failed:\n' + done.stdout + done.stderr)
    data = Path(output).read_bytes()
    return dict(output=str(output), size=len(data), sha256=hashlib.sha256(data).hexdigest(),
                poster=[image.width, image.height], delta_sha256=delta['sha256'],
                archives=[(a['path'], a['patched_sha256'][:16]) for a in delta['archives']])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--keep-delta', action='store_true',
                        help='reuse installer/yama.bin instead of rebuilding it')
    arguments = parser.parse_args()
    print(json.dumps(build(not arguments.keep_delta), indent=2))
