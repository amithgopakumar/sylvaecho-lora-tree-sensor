#!/usr/bin/env python3
"""Upload a Zephyr hex file to the XIAO nRF52840 over USB (serial DFU).

Usage: upload.py zephyr.hex
Press the reset button twice, quickly, when asked: that starts the bootloader.
"""
import os
import subprocess
import sys
import time
from pathlib import Path

from serial.tools import list_ports

NRFUTIL = next(iter(sorted(Path.home().glob(
    '.platformio/packages/framework-arduinoadafruitnrf52/tools/adafruit-nrfutil/*/adafruit-nrfutil*'))), None)
WAIT_S = 600


def bootloader():
    # Seeed's USB ID; product IDs from 0x8000 up are running programs, not the bootloader
    return next((p.device for p in list_ports.comports() if p.vid == 0x2886 and p.pid < 0x8000), None)


def running():
    return any(p.vid == 0x2FE3 for p in list_ports.comports())


def wait_for(check, seconds):
    end = time.time() + seconds
    while time.time() < end:
        found = check()
        if found:
            return found
        time.sleep(0.3)
    return None


def main():
    hex_file = Path(sys.argv[1])
    if not hex_file.exists():
        sys.exit(f'No firmware at {hex_file}: build it first.')
    if NRFUTIL is None:
        sys.exit('adafruit-nrfutil not found: install the Adafruit nRF52 package in PlatformIO.')
    env = {**os.environ, 'LANG': 'en_US.UTF-8', 'LC_ALL': 'en_US.UTF-8'}
    package = hex_file.with_name('upload.zip')

    print('1/3  Packing the program', flush=True)
    subprocess.run([NRFUTIL, 'dfu', 'genpkg', '--dev-type', '0x0052', '--application', hex_file, package],
                   check=True, env=env, stdout=subprocess.DEVNULL)

    if not bootloader():
        print('2/3  Press the RESET button TWICE, quickly', flush=True)
    port = wait_for(bootloader, WAIT_S)
    if not port:
        sys.exit('The board did not start its bootloader. Check the USB cable and try again.')
    time.sleep(1)

    print('3/3  Uploading to the nRF52840', flush=True)
    subprocess.run([NRFUTIL, 'dfu', 'serial', '-pkg', package, '-p', port, '-b', '115200', '--singlebank'],
                   check=True, env=env)
    if wait_for(running, 20):
        print('Done: the new program is running.')
    else:
        print('Uploaded. The board has not shown up on USB yet: press reset once.')


if __name__ == '__main__':
    main()
