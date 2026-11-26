"""Constants for the Risco ProSYS (ACM) integration."""

DOMAIN = "prosys"

CONF_REMOTE_ID = "remote_id"
CONF_ACCESS_CODE = "access_code"
CONF_USER_CODE = "user_code"        # checked by HA only; the panel commands need no user code
CONF_CONTROL = "control"            # False = read only (default)
CONF_AUTO_CLOCK = "auto_clock_sync"
CONF_ALLOW_BYPASS = "allow_bypass"  # extra opt-in on top of control (bypass weakens protection)

DEFAULT_PORT = 3000
SCAN_INTERVAL_S = 3                 # ~2 s median detection, stable for 2 h
TROUBLES_EVERY = 10                 # read troubles (command 3) every 10th cycle (~30 s)
MAX_SILENT_FAILURES = 3             # tolerate RiscoUD in parallel before unavailable
CLOCK_SYNC_MIN_DIFF_S = 120
CLOCK_SYNC_COOLDOWN_S = 600
COMMAND_CONFIRM_S = 10              # wait for the state change after a command (tests: 2-4 s)
TIMER_RETRY_S = 600                 # retry reading system timers when setup could not
