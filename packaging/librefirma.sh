#!/usr/bin/python3 -I
# Launcher installed as /usr/bin/librefirma. The application and the few
# Python libraries Debian/Ubuntu don't ship in a recent enough version live
# in /usr/lib/librefirma (found relative to this file, so it also works from
# an unpacked package).
import os
import sys

_lib = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "lib", "librefirma")
sys.path[:0] = [_lib, os.path.join(_lib, "vendor")]

from librefirma.app import main  # noqa: E402

sys.exit(main(sys.argv))
