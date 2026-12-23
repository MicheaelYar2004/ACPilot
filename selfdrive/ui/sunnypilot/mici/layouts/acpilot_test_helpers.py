"""Read-only helpers for ACpilot's isolated, off-road audio review."""
import time

MAX_TELEMETRY_AGE = 2.0

# One catalog for both parked-only test screens. "Current sound" means
# the file referenced by the existing live audio map for this alert role;
# playing it here does not publish an alert or verify live event delivery.
# Rows with the same stock filename represent separate existing event roles.
CURRENT_AUDIO_TESTS = (
  ("Engage", "engage.wav", "Engage"),
  ("Disengage", "disengage.wav", "Disengage"),
  ("Engagement refused", "refuse.wav", "Engagement refused"),
  ("Shared prompt", "prompt.wav", "General notification"),
  ("Steering unavailable", "prompt.wav", "Steering unavailable"),
  ("Steering limit", "prompt.wav", "Steering limit"),
  ("Soft takeover", "warning_soft.wav", "Soft takeover"),
  ("Emergency takeover", "warning_immediate.wav", "Emergency takeover"),
  ("Driver distracted", "prompt_distracted.wav", "Driver distracted"),
  ("Green light", "prompt.wav", "Green light"),
  ("Lead departure", "prompt.wav", "Lead departure"),
  ("Speed-limit confirm", "prompt_single_low.wav", "Speed-limit confirm"),
  ("Speed-limit adjust", "prompt_single_high.wav", "Speed-limit adjust"),
  ("Lane departure", "prompt.wav", "Lane departure"),
)

# User-selected alternatives not mapped to their respective live event roles.
# Keep the selected role visible even when another role uses the same audio.
# The green-light and two speed-limit selections match their current files
# byte-for-byte and are deliberately not duplicated here.
CUSTOM_AUDIO_TESTS = (
  ("Custom engage", "01-engage.wav", "Engage"),
  ("Custom disengage", "02-disengage.wav", "Disengage"),
  ("Custom refused", "03-engagement-refused.wav", "Engagement refused"),
  ("Custom general", "04-general-notification.wav", "General notification"),
  ("Custom steering unavailable", "05-steering-temporarily-unavailable.wav", "Steering unavailable"),
  ("Custom steering limit", "06-steering-limit-take-control.wav", "Steering limit"),
  ("Custom soft takeover", "07-soft-takeover-warning.wav", "Soft takeover"),
  ("Custom emergency takeover", "08-emergency-takeover.wav", "Emergency takeover"),
  ("Custom driver distracted", "09-driver-distracted-unresponsive.wav", "Driver distracted"),
  ("Custom lane departure", "15-lane-departure-warning.wav", "Lane departure"),
)

TEST_CATALOG = (
  tuple((label, filename, "Current sound", example) for label, filename, example in CURRENT_AUDIO_TESTS)
  + tuple((label, filename, "Custom preview", example) for label, filename, example in CUSTOM_AUDIO_TESTS)
)
REVIEW_ALERTS = tuple((label, filename) for label, filename, _, _ in TEST_CATALOG)
REVIEW_FILENAMES = frozenset(filename for _, filename in REVIEW_ALERTS)
REVIEW_SOURCE = {label: source for label, _, source, _ in TEST_CATALOG}
REVIEW_SCENARIO = {label: example for label, _, _, example in TEST_CATALOG}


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


def preview_allowed(sm, started, ignition, engaged, now=None):
  """Fail closed unless fresh telemetry confirms physical ignition is off.

  Preview playback must also have an idle stock sound daemon. No vehicle
  commands, Params writes, alert events, or safety settings are involved.
  """
  if started or ignition or engaged:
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
