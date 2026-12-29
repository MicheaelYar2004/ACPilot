"""ACpilot read-only diagnostic presentation for native openpilot v1.0.

No publisher, Params writes, device control, CAN access, or health certification.
Missing and invalid telemetry stays unknown; displayed statuses are observations.
"""
import math
import time

UNKNOWN = "Unknown"
RECEIVING = "Receiving"

PAGES = {
  "channel": (("parked evidence", "park_evidence"), ("switch availability", "channel_gate")),
  "system": (("device state", "deviceState"), ("panda messages", "pandaStates"),
             ("manager messages", "managerState"), ("expected services", "processes"),
             ("storage free", "storage"), ("memory use", "memory"),
             ("device temperature", "thermal"), ("panda fault report", "panda_fault"),
             ("driver monitoring", "driverMonitoringState"), ("calibration", "calibration")),
  "vehicle": (("vehicle state", "carState"), ("speed", "speed"), ("gear", "gear"),
              ("brake pedal", "brake"), ("accelerator", "gas"), ("cruise state", "cruise"),
              ("longitudinal config", "long_config"), ("blind spot support", "bsm"),
              ("radar objects", "radar_config"), ("lead source", "lead"),
              ("stock AEB report", "aeb"), ("GPS messages", "gps")),
  "steering": (("vehicle state", "carState"), ("steering angle", "steering_angle"),
               ("steering torque", "steering_torque"), ("driver steering", "steering_pressed"),
               ("steering fault report", "steer_fault"), ("configured min speed", "min_steer"),
               ("lateral control", "lat_active"), ("reported torque output", "torque_output")),
  "acc": (("cruise state", "cruise"), ("set speed", "cruise_speed"),
          ("longitudinal config", "long_config"), ("longitudinal active", "long_active"),
          ("radar objects", "radar_config"), ("lead source", "lead"), ("stock AEB report", "aeb")),
  "ai": (("model messages", "modelV2"), ("driver monitoring", "driverMonitoringState"),
         ("road camera", "road_camera"), ("driver camera", "driverStateV2"),
         ("calibration", "calibration"), ("analysis mode", "ai_mode")),
  "logs": (("manager messages", "managerState"), ("loggerd", "loggerd"), ("uploader", "uploader"),
           ("storage free", "storage"), ("upload mode", "upload_mode")),
  "coasting": (("analysis mode", "coast_mode"), ("model messages", "modelV2"),
               ("vehicle state", "carState"), ("radar messages", "radarState"),
               ("lead source", "lead"), ("telemetry session", "observer_state"),
               ("sample count", "observer_samples"), ("missing/stale", "observer_missing"),
               ("radar-associated", "observer_radar"), ("vision-only", "observer_vision"),
               ("no lead reported", "observer_no_lead")),
}


def topic_state(sm, topic, now, max_age=2.0):
  try:
    if sm.recv_frame[topic] <= 0:
      return "Not observed"
    if not sm.alive[topic] or not 0 <= now - sm.recv_time[topic] <= max_age:
      return "Stale / offline"
    if not sm.valid[topic]:
      return "Invalid"
    return RECEIVING
  except (AttributeError, KeyError, TypeError, ValueError):
    return UNKNOWN


def value(sm, topic, now, converter, max_age=2.0):
  if topic_state(sm, topic, now, max_age) != RECEIVING:
    return UNKNOWN
  try:
    return converter(sm[topic])
  except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
    return UNKNOWN


def number(raw, unit, factor=1.0, low=None, high=None):
  if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw):
    return UNKNOWN
  if (low is not None and raw < low) or (high is not None and raw > high):
    return UNKNOWN
  return f"{raw * factor:.1f} {unit}"


def flag(raw, yes, no):
  return yes if raw is True else no if raw is False else UNKNOWN


def process_state(manager, name):
  matches = [p for p in manager.processes if p.name == name]
  if len(matches) != 1:
    return UNKNOWN
  p = matches[0]
  if p.running:
    return "Running"
  return "Expected / stopped" if p.shouldBeRunning else "Idle by design"


def process_summary(manager):
  expected = [p for p in manager.processes if p.shouldBeRunning]
  if not expected:
    return "None expected"
  return f"{sum(p.running for p in expected)}/{len(expected)} running"


def panda_faults(pandas):
  if not len(pandas) or any(str(p.pandaType) == "unknown" for p in pandas):
    return UNKNOWN
  fault = any(p.heartbeatLost or str(p.faultStatus) != "none" or len(p.faults) for p in pandas)
  return "Fault reported" if fault else "None reported"


def lead_source(radar):
  lead = radar.leadOne
  if not lead.present:
    return "No lead reported"
  return "Radar-associated" if lead.radar else "Vision-only"


def steering_fault(car):
  if car.steerFaultPermanent:
    return "Permanent reported"
  if car.steerFaultTemporary:
    return "Temporary reported"
  return "None reported"


def parked_evidence(sm, now):
  """Read-only gate observation, not permission to update or reboot.

  Explicit fresh park gear, zero speed, no ignition, no controls, and
  healthy message metadata are required. Offroad alone is not sufficient.
  Vehicle messages may disappear when ignition goes off; remain locked.
  """
  topics = {"carState": 0.5, "pandaStates": 0.5, "selfdriveState": 0.5, "deviceState": 2.0}
  if any(topic_state(sm, name, now, age) != RECEIVING for name, age in topics.items()):
    return "Locked: missing/stale evidence"
  try:
    cs, pandas, ss, device = (sm[name] for name in topics)
    if (not len(pandas) or any(str(p.pandaType) == "unknown" or p.heartbeatLost is not False
                              or str(p.faultStatus) != "none" or len(p.faults) for p in pandas)):
      return "Locked: panda state uncertain"
    speed = cs.vEgo
    if isinstance(speed, bool) or not isinstance(speed, (int, float)) or not math.isfinite(speed):
      return "Locked: speed uncertain"
    if (str(cs.gearShifter) != "park" or speed != 0 or cs.cruiseState.enabled is not False
        or ss.enabled is not False or ss.active is not False or str(ss.state) != "disabled"
        or device.started is not False or any(p.ignitionLine is not False or p.ignitionCan is not False
                                              or p.controlsAllowed is not False for p in pandas)):
      return "Locked: vehicle not verified parked"
    return "Park evidence observed; still locked"
  except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
    return "Locked: incomplete evidence"


class RuntimeObservation:
  """2 Hz read-only telemetry coverage; optional bounded aggregate log payloads."""
  def __init__(self):
    self.active = False
    self.last = None
    self.counts = None
    self.next_report_at = None
    self.end_report_pending = False

  def update(self, sm, started, now, received_since_started):
    if started is not True:
      if self.active:
        self.end_report_pending = True
      self.active = False
      return
    if not self.active:
      self.active = True
      self.last = None
      self.counts = dict(samples=0, missing=0, radar=0, vision=0, no_lead=0)
      self.next_report_at = now + 30.0
      self.end_report_pending = False
    if self.last is not None and 0 <= now - self.last < 0.5:
      return
    self.last = now
    self.counts["samples"] += 1
    try:
      topics = ("carState", "radarState", "modelV2")
      if not all(received_since_started(t) and topic_state(sm, t, now, 0.5) == RECEIVING for t in topics):
        self.counts["missing"] += 1
        return
      lead = sm["radarState"].leadOne
      if lead.present is True:
        if lead.radar is True:
          self.counts["radar"] += 1
        elif lead.radar is False:
          self.counts["vision"] += 1
        else:
          self.counts["missing"] += 1
      elif lead.present is False:
        self.counts["no_lead"] += 1
      else:
        self.counts["missing"] += 1
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
      self.counts["missing"] += 1

  def take_log_report(self, now):
    """Consume a periodic or final aggregate only; no identifiers or raw telemetry."""
    if self.counts is None:
      return None
    if self.end_report_pending:
      self.end_report_pending = False
      phase = "end"
    elif self.active and self.next_report_at is not None and now >= self.next_report_at:
      self.next_report_at = now + 30.0
      phase = "periodic"
    else:
      return None
    return {"schema": 1, "phase": phase, "counts": dict(self.counts)}

  def report(self):
    counts = self.counts or {}
    state = "Live session" if self.active else "Last session" if counts else "No session"
    return {"observer_state": state,
            **{f"observer_{k}": str(counts[k]) if k in counts else UNKNOWN
               for k in ("samples", "missing", "radar", "vision", "no_lead")}}


def snapshot(sm, now=None, observer=None):
  """Only local, currently available message fields. No persistence or actuation."""
  now = time.monotonic() if now is None else now
  def read(topic, converter, max_age=2.0):
    return value(sm, topic, now, converter, max_age)
  def cp(converter):
    # carParams is slow and may be absent offroad; do not infer vehicle status.
    return read("carParams", converter, 70.0)
  def cs(converter):
    return read("carState", converter, 0.5)
  result = {topic: topic_state(sm, topic, now) for topic in (
    "deviceState", "pandaStates", "managerState", "driverMonitoringState", "carState", "modelV2", "radarState", "driverStateV2")}
  result.update({
    "park_evidence": parked_evidence(sm, now),
    "channel_gate": "Locked: bench and recovery pending",
    "processes": read("managerState", process_summary),
    "storage": read("deviceState", lambda d: number(d.freeSpacePercent, "%", low=0, high=100)),
    "memory": read("deviceState", lambda d: number(d.memoryUsagePercent, "%", low=0, high=100)),
    "thermal": read("deviceState", lambda d: str(d.thermalStatus)),
    "panda_fault": read("pandaStates", panda_faults),
    "calibration": read("extrinsicsCalibration", lambda d: str(d.calStatus)),
    "speed": cs(lambda d: number(d.vEgo, "mph", 2.236936, 0)),
    "gear": cs(lambda d: str(d.gearShifter)),
    "brake": cs(lambda d: flag(d.brakePressed, "Pressed", "Not pressed")),
    "gas": cs(lambda d: flag(d.gasPressed, "Pressed", "Not pressed")),
    "cruise": cs(lambda d: flag(d.cruiseState.enabled, "Enabled reported", "Not enabled")),
    "cruise_speed": cs(lambda d: number(d.cruiseState.speed, "mph", 2.236936, 0) if d.cruiseState.enabled else "Not enabled"),
    "long_config": cp(lambda d: flag(d.openpilotLongitudinalControl, "openpilot configured", "Stock configured")),
    "bsm": cp(lambda d: flag(d.enableBsm, "Reported supported", "Not supported")),
    "radar_config": cp(lambda d: flag(d.radarUnavailable, "Unavailable", "Configured available")),
    "lead": read("radarState", lead_source, 0.5),
    "aeb": cs(lambda d: flag(d.stockAeb, "Intervention reported", "Not reported")),
    "gps": RECEIVING if any(topic_state(sm, t, now) == RECEIVING for t in ("gpsLocation", "gpsLocationExternal")) else "No fresh GPS",
    "steering_angle": cs(lambda d: number(d.steeringAngleDeg, "deg")),
    "steering_torque": cs(lambda d: number(d.steeringTorque, "native units")),
    "steering_pressed": cs(lambda d: flag(d.steeringPressed, "Reported", "Not reported")),
    "steer_fault": cs(steering_fault),
    "min_steer": cp(lambda d: number(d.minSteerSpeed, "mph", 2.236936, 0)),
    "lat_active": read("carControl", lambda d: flag(d.latActive, "Reported active", "Not active"), 0.5),
    "long_active": read("carControl", lambda d: flag(d.longActive, "Reported active", "Not active"), 0.5),
    "torque_output": read("carOutput", lambda d: number(d.actuatorsOutput.torque, "normalized"), 0.5),
    "road_camera": topic_state(sm, "narrowRoadCameraState", now),
    "loggerd": read("managerState", lambda d: process_state(d, "loggerd")),
    "uploader": read("managerState", lambda d: process_state(d, "uploader")),
    "ai_mode": "Read-only / no AI control",
    "upload_mode": "Standard log/upload policy",
    "coast_mode": "Offline replay only",
  })
  result.update((observer if observer is not None else RuntimeObservation()).report())
  return result
