"""Read-only helpers for ACpilot's isolated, off-road audio review."""
import time
import math

MAX_TELEMETRY_AGE = 2.0

# Parked-only catalog; "Mapped file" describes the source routing at the
# reviewed branch revision, NOT a validated real-world alert or playback.
# "Preview only" describes separately uploaded files not referenced by the
# existing alert engine. The preview never publishes a driving event.
# Selected role rows use unnumbered filenames; additional mapped comparisons
# expose shared audio and escalation without pretending new routes exist.
SELECTED_AUDIO_TESTS = (
  ("Engage", "engage.wav", "Mapped file", "Engage"),
  ("Disengage", "disengage.wav", "Mapped file", "Disengage"),
  ("Engagement refused", "refuse.wav", "Mapped file", "Engagement refused"),
  ("General notification", "prompt.wav", "Mapped file", "General notification"),
  ("Steering unavailable", "steering_unavailable.wav", "Candidate mapping", "Steering unavailable"),
  ("Steering limit", "steering_limit.wav", "Candidate mapping", "Steering limit"),
  ("Soft takeover", "warning_soft.wav", "Mapped file", "Soft takeover"),
  ("Emergency takeover", "warning_immediate.wav", "Mapped file", "Emergency takeover"),
  ("Driver distracted", "prompt_distracted.wav", "Mapped file", "Driver distracted"),
  ("Green light", "green_light.wav", "Mapped file", "Green light"),
  ("Lead departure", "green_light.wav", "Shared chime", "Lead departure"),
  ("Speed-limit confirm", "prompt_single_low.wav", "Mapped file", "Speed-limit confirm"),
  ("Speed-limit adjust", "prompt_single_high.wav", "Mapped file", "Speed-limit adjust"),
  ("Lane departure", "lane_departure.wav", "Candidate mapping", "Lane departure"),
)

CURRENT_AUDIO_TESTS = (
  ("Lead departure (alt)", "lead_departure.wav", "Preview only", "Lead departure"),
  ("Lane departure (shared)", "prompt.wav", "Fallback comparison", "Lane departure"),
  ("Steering limit (shared)", "prompt.wav", "Fallback comparison", "Steering limit"),
  ("Steering unavailable: refused", "refuse.wav", "Mapped file", "Steering unavailable"),
  ("Steering unavailable: soft", "warning_soft.wav", "Mapped file", "Soft takeover"),
  ("Steering unavailable: urgent", "warning_immediate.wav", "Mapped file", "Emergency takeover"),
)

TEST_CATALOG = SELECTED_AUDIO_TESTS + CURRENT_AUDIO_TESTS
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


def parked_state_allowed(sm, started, ignition, engaged, now=None):
  """Read-only entry guard: fresh physical ignition-off, idle controls."""

  if started or ignition or engaged:
    return False
  now = time.monotonic() if now is None else now
  if any(topic_state(sm, topic, now) != "Online" for topic in ("deviceState", "pandaStates")):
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
    return True
  except (AttributeError, KeyError, TypeError, ValueError):
    return False


def preview_allowed(sm, started, ignition, engaged, now=None):
  """Playback also requires fresh manager telemetry and idle stock soundd."""
  now = time.monotonic() if now is None else now
  if not parked_state_allowed(sm, started, ignition, engaged, now):
    return False
  if topic_state(sm, "managerState", now) != "Online":
    return False
  try:
    soundd = [p for p in sm["managerState"].processes if p.name == "soundd"]
    return len(soundd) == 1 and not soundd[0].running and not soundd[0].shouldBeRunning
  except (AttributeError, KeyError, TypeError, ValueError):
    return False


# Visual-only guard. It does not authorize any sample playback or publish an
# alert, and is deliberately more restrictive than an ordinary stopped vehicle.
def ignition_on_visual_allowed(sm, started, ignition, engaged, now=None):
  if not started or not ignition or engaged:
    return False
  now = time.monotonic() if now is None else now
  fast = ("carState", "selfdriveState", "selfdriveStateSP", "carControl")
  topics = ("deviceState", "pandaStates") + fast
  if any(topic_state(sm, topic, now) != "Online" for topic in topics):
    return False
  try:
    if any(not 0 <= now - sm.recv_time[t] <= .25 for t in fast):
      return False
    if not sm["deviceState"].started:
      return False
    pandas = sm["pandaStates"]
    if not len(pandas) or not any(p.ignitionLine or p.ignitionCan for p in pandas):
      return False
    for p in pandas:
      if (str(p.pandaType) == "unknown" or p.controlsAllowed or
          p.controlsAllowedLateral or p.controlsAllowedLongitudinal or
          p.heartbeatLost or str(p.faultStatus) != "none" or len(p.faults)):
        return False
    cs = sm["carState"]
    if (str(cs.gearShifter) != "park" or not cs.standstill
        or not math.isfinite(cs.vEgo) or not math.isfinite(cs.vEgoRaw)
        or abs(cs.vEgo) > .01 or abs(cs.vEgoRaw) > .01):
      return False
    ss = sm["selfdriveState"]
    if (ss.enabled or ss.active or str(ss.alertSize) != "none"
        or str(ss.alertStatus) != "normal" or str(ss.alertSound) != "none"
        or bool(ss.alertText1) or bool(ss.alertText2)):
      return False
    mads = sm["selfdriveStateSP"].mads
    cc = sm["carControl"]
    if mads.enabled or mads.active or cc.enabled or cc.latActive or cc.longActive:
      return False
    return True
  except (AttributeError, KeyError, TypeError, ValueError):
    return False
