"""`python -m kvmctl ...`: the same as the `kvmctl` command."""

import sys

from .cli import console

sys.exit(console())
