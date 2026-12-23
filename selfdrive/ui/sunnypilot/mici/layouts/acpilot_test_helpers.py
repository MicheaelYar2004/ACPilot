"""Read-only helpers for ACpilot's isolated, off-road audio review."""
import time

MAX_TELEMETRY_AGE = 2.0

REVIEW_ALERTS = (
  ("Engage", "01-engage.wav"),
  ("Disengage", "02-disengage.wav"),
  ("Engagement refused", "03-engagement-refused.wav"),
  ("General notification", "04-general-notification.wav"),
  ("Steering unavailable", "05-steering-temporarily-unavailable.wav"),
  ("Steering limit", "06-steering-limit-take-control.wav"),
  ("Soft takeover", "07-soft-takeover-warning.wav"),
  ("Emergency takeover", "08-emergency-takeover.wav"),
  ("Driver distracted", "09-driver-distracted-unresponsive.wav"),
  ("Forward collision", "10-forward-collision-warning.wav"),
  ("Green light", "12-green-light-notification.wav"),
  ("Speed-limit confirm", "13-speed-limit-confirmation.wav"),
  ("Speed-limit adjust", "14-speed-limit-adjustment.wav"),
  ("Lane departure", "15-lane-departure-warning.wav"),
)
REVIEW_FILENAMES = frozenset(filename for _, filename in REVIEW_ALERTS)


def topic_state(sm, topic, now=None):
  """Report message availability, not the health of an entire subsystem."""
  now = time.monotonic() if now is None else now
  try:
    if sm.recv_frame[topic] <= 0:
      return "Unknown"
    if not sm.alive[topic] or not 0 <= now - sm.recv_time[topic] <= MAX_TELEMETRY_AGE:
      return "Offline / stale"
    if not sm.valid[topic]:
      return "Fault / invalid"
    return "Online"
  except (AttributeError, KeyError, TypeError, ValueError):
    return "Unknown"


def preview_allowed(sm, started, ignition, engaged, now=None, *, offroad_mode=False):
  """Fail closed unless fresh telemetry confirms physical ignition is off.

  Preview playback also requires explicit Offroad Mode and an idle stock sound daemon. No vehicle
  commands, Params writes, alert events, or safety settings are involved.
  """
  if not offroad_mode or started or ignition or engaged:
    return False
  now = time.monotonic() if now is None else now
  if any(topic_state(sm, topic, now) != "Online" for topic in ("deviceState", "pandaStates", "managerState")):
    return False
  try:
    if sm["deviceState"].started:
      return False
    pandas = sm["pandaStates"]
    if len(pandas) == 0:
      return False
    for panda in pandas:
      if (str(panda.pandaType) == "unknown" or panda.ignitionLine or panda.ignitionCan
          or panda.controlsAllowed or panda.controlsAllowedLateral or panda.controlsAllowedLongitudinal
          or panda.heartbeatLost or str(panda.faultStatus) != "none" or len(panda.faults)):
        return False
    soundd = [p for p in sm["managerState"].processes if p.name == "soundd"]
    return len(soundd) == 1 and not soundd[0].running and not soundd[0].shouldBeRunning
  except (AttributeError, KeyError, TypeError, ValueError):
    return False


def status_tone(value):
  """Classify explicit status labels, not unverified subsystem health."""
  state = str(value).strip().lower()
  if state.startswith("fault"):
    return "fault"
  if state == "online" or state.startswith("online /"):
    return "online"
  # Offline, unknown, disabled, and raw measurements stay neutral.
  return "neutral"
