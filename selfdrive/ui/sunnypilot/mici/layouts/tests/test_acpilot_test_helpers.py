from types import SimpleNamespace as NS

from openpilot.selfdrive.ui.sunnypilot.mici.layouts.acpilot_test_helpers import REVIEW_ALERTS, REVIEW_FILENAMES, preview_allowed, status_tone, topic_state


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
  assert preview_allowed(FakeSM(), False, False, False, now=10.5, offroad_mode=True)


def test_guard_rejects_active_started_ignition_or_engaged():
  for values in [(True, False, False), (False, True, False), (False, False, True)]:
    assert not preview_allowed(FakeSM(), *values, now=10.5, offroad_mode=True)


def test_guard_rejects_missing_stale_or_invalid_telemetry():
  for source in ("deviceState", "pandaStates", "managerState"):
    sm = FakeSM()
    sm.recv_time[source] = 0
    assert not preview_allowed(sm, False, False, False, now=10.5, offroad_mode=True)
    sm = FakeSM()
    sm.valid[source] = False
    assert not preview_allowed(sm, False, False, False, now=10.5, offroad_mode=True)
    sm = FakeSM()
    sm.recv_frame[source] = 0
    assert not preview_allowed(sm, False, False, False, now=10.5, offroad_mode=True)


def test_guard_rejects_physical_ignition_controls_or_panda_fault():
  for field in ("ignitionLine", "ignitionCan", "controlsAllowed", "controlsAllowedLateral",
                "controlsAllowedLongitudinal", "heartbeatLost"):
    sm = FakeSM()
    setattr(sm["pandaStates"][0], field, True)
    assert not preview_allowed(sm, False, False, False, now=10.5, offroad_mode=True)
  sm = FakeSM()
  sm["pandaStates"][0].faults = ["fault"]
  assert not preview_allowed(sm, False, False, False, now=10.5, offroad_mode=True)
  sm = FakeSM()
  sm["pandaStates"] = []
  assert not preview_allowed(sm, False, False, False, now=10.5, offroad_mode=True)


def test_guard_never_competes_with_stock_soundd():
  for name in ("running", "shouldBeRunning"):
    sm = FakeSM()
    setattr(sm["managerState"].processes[0], name, True)
    assert not preview_allowed(sm, False, False, False, now=10.5, offroad_mode=True)
  sm = FakeSM()
  sm["managerState"].processes = []
  assert not preview_allowed(sm, False, False, False, now=10.5, offroad_mode=True)


def test_status_never_reports_unseen_messages_online():
  sm = FakeSM()
  sm.recv_frame["deviceState"] = 0
  assert topic_state(sm, "deviceState", now=10.5) == "Unknown"
  sm = FakeSM()
  sm.valid["deviceState"] = False
  assert topic_state(sm, "deviceState", now=10.5) == "Fault / invalid"
  assert topic_state(FakeSM(), "deviceState", now=40.0) == "Offline / stale"


def test_only_explicit_review_filenames_are_selectable():
  assert len(REVIEW_ALERTS) == len(REVIEW_FILENAMES) == 14
  assert "01-engage-tizi.wav" not in REVIEW_FILENAMES
  assert "02-disengage-tizi.wav" not in REVIEW_FILENAMES
  assert not {"engage.wav", "disengage.wav", "warning_immediate.wav", "warning_soft.wav", "../warning_soft.wav"} & REVIEW_FILENAMES


def test_preview_still_requires_explicit_offroad_mode():
  assert not preview_allowed(FakeSM(), False, False, False, now=10.5)
  assert not preview_allowed(FakeSM(), False, False, False, now=10.5, offroad_mode=False)
  assert preview_allowed(FakeSM(), False, False, False, now=10.5, offroad_mode=True)


def test_status_colors_only_certify_explicit_state():
  for value in ("Online", "Online / no reported faults", "Online / receiving data"):
    assert status_tone(value) == "online"
  for value in ("Fault / invalid", "Fault: manager stopped", "Fault reported"):
    assert status_tone(value) == "fault"
  for value in ("Offline / stale", "Unknown", "Unknown / no panda", "Disabled", "Enabled / backend unknown", "100%", "green"):
    assert status_tone(value) == "neutral"
