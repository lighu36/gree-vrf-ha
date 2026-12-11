"""Constants for the Gree+ VRF integration."""

from datetime import timedelta
import logging

DOMAIN = "gree_vrf"
LOGGER = logging.getLogger(__package__)

CONF_REGION = "region"

# The gateway does not push status after a command, so polling is the only way
# to notice changes made from a wired controller or the Gree+ app. 11 units take
# ~1.2 s in total (MAX_IN_FLIGHT=3), so a short interval is cheap and keeps the
# indoor temperature close to what the Gree+ app shows.
POLL_INTERVAL = timedelta(seconds=20)

# Minimum time between re-reading gateway keys from the cloud.
KEY_REFRESH_COOLDOWN = 300
