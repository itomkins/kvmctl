"""The one exception type the CLI turns into a single stderr line and exit code 1.

Raise it for faults with a cause the user can act on: bad config, a missing
password file, an unreachable device, a device response that is not what we
expect. Anything else is a programming bug and is left to crash with a traceback.
"""


class KvmctlError(Exception):
    pass


class ConfigError(KvmctlError):
    pass
