from types import SimpleNamespace as NS

from openpilot.selfdrive.ui.sunnypilot.mici.layouts.acpilot_test_helpers import REVIEW_ALERTS, REVIEW_FILENAMES, parked_state_allowed, preview_allowed, topic_state


class FakeSM(dict):
  def __init__(self):
    super().__init__(
      deviceState=NS(started=False),
      pandaStates=[NS(pandaType="known", ignitionLine=False, ignitionCan=False, controlsAllowed=False,
                      controlsAllowedLateral=False, controlsAllowedLongitudinal=False, heartbeatLost=False,
                      faultStatus="none", faults=[])],
      managerState=NS(processes=[NS(name="soundd", running=False, shouldBeRunning=False)]))
    self.recv_frame = dict.fromkeys(self, 1)
    self.recv_time = dict.fromkeys(self, 10.0)
    self.alive = dict.fromkeys(self, True)
    self.valid = dict.fromkeys(self, True)


def test_guard_allows_fresh_ignition_off_idle_soundd():
  assert preview_allowed(FakeSM(), False, False, False, now=10.5)


def test_guard_rejects_active_started_ignition_or_engaged():
  for values in [(True, False, False), (False, True, False), (False, False, True)]:
    assert not preview_allowed(FakeSM(), *values, now=10.5)


def test_guard_rejects_missing_stale_or_invalid_telemetry():
  for source in ("deviceState", "pandaStates", "managerState"):
    sm = FakeSM()
    sm.recv_time[source] = 0
    assert not preview_allowed(sm, False, False, False, now=10.5)
    sm = FakeSM()
    sm.valid[source] = False
    assert not preview_allowed(sm, False, False, False, now=10.5)
    sm = FakeSM()
    sm.recv_frame[source] = 0
    assert not preview_allowed(sm, False, False, False, now=10.5)


def test_guard_rejects_physical_ignition_controls_or_panda_fault():
  for field in ("ignitionLine", "ignitionCan", "controlsAllowed", "controlsAllowedLateral",
                "controlsAllowedLongitudinal", "heartbeatLost"):
    sm = FakeSM()
    setattr(sm["pandaStates"][0], field, True)
    assert not preview_allowed(sm, False, False, False, now=10.5)
  sm = FakeSM()
  sm["pandaStates"][0].faults = ["fault"]
  assert not preview_allowed(sm, False, False, False, now=10.5)
  sm = FakeSM()
  sm["pandaStates"] = []
  assert not preview_allowed(sm, False, False, False, now=10.5)


def test_guard_never_competes_with_stock_soundd():
  for name in ("running", "shouldBeRunning"):
    sm = FakeSM()
    setattr(sm["managerState"].processes[0], name, True)
    assert not preview_allowed(sm, False, False, False, now=10.5)
  sm = FakeSM()
  sm["managerState"].processes = []
  assert not preview_allowed(sm, False, False, False, now=10.5)


def test_status_never_reports_unseen_messages_online():
  sm = FakeSM()
  sm.recv_frame["deviceState"] = 0
  assert topic_state(sm, "deviceState", now=10.5) == "Unknown"
  sm = FakeSM()
  sm.valid["deviceState"] = False
  assert topic_state(sm, "deviceState", now=10.5) == "Fault / invalid"
  assert topic_state(FakeSM(), "deviceState", now=40.0) == "Offline / stale"


def test_only_explicit_review_filenames_are_selectable():
  assert len(REVIEW_ALERTS) == 18
  assert not {"Lane departure (shared)", "Steering limit (shared)"} & dict(REVIEW_ALERTS).keys()
  assert len(REVIEW_FILENAMES) == 14
  assert len({label for label, _ in REVIEW_ALERTS}) == len(REVIEW_ALERTS)
  assert REVIEW_FILENAMES == {
    "engage.wav", "disengage.wav", "refuse.wav", "prompt.wav",
    "steering_unavailable.wav", "steering_limit.wav", "warning_soft.wav",
    "warning_immediate.wav", "prompt_distracted.wav", "green_light.wav",
    "lead_departure.wav", "prompt_single_low.wav", "prompt_single_high.wav",
    "lane_departure.wav",
  }
  assert all(not filename[:2].isdigit() and "/" not in filename and "\\" not in filename
             for filename in REVIEW_FILENAMES)
  assert "../warning_soft.wav" not in REVIEW_FILENAMES


def test_entry_and_playback_have_distinct_readiness():
  sm = FakeSM()
  assert parked_state_allowed(sm, False, False, False, now=10.5)
  for field in ("running", "shouldBeRunning"):
    sm = FakeSM()
    setattr(sm["managerState"].processes[0], field, True)
    assert parked_state_allowed(sm, False, False, False, now=10.5)
    assert not preview_allowed(sm, False, False, False, now=10.5)
  sm = FakeSM()
  sm.valid["managerState"] = False
  assert parked_state_allowed(sm, False, False, False, now=10.5)
  assert not preview_allowed(sm, False, False, False, now=10.5)
  for field in ("deviceState", "pandaStates"):
    sm = FakeSM()
    sm.valid[field] = False
    assert not parked_state_allowed(sm, False, False, False, now=10.5)
  for flags in ((True, False, False), (False, True, False), (False, False, True)):
    assert not parked_state_allowed(FakeSM(), *flags, now=10.5)


def test_advisory_rows_follow_verified_shared_sound():
  mapping = dict(REVIEW_ALERTS)
  assert mapping["Green light"] == "green_light.wav"
  assert mapping["Lead departure"] == "green_light.wav"
  assert mapping["Lead departure (alt)"] == "lead_departure.wav"
