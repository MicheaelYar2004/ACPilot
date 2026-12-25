"""Draft Mici Test menu: read-only telemetry and parked audio auditions.

This page auditions existing current and custom review assets in isolation,
never changes the driving-alert map, and does not simulate a driving event.
"""
import os
import subprocess
import sys
import time
import pyray as rl

from openpilot.selfdrive.ui.mici.widgets.button import BigButton
from openpilot.selfdrive.ui.sunnypilot.mici.layouts.acpilot_test_helpers import (
  REVIEW_ALERTS, REVIEW_FILENAMES, REVIEW_SOURCE, parked_state_allowed, preview_allowed, topic_state,
)
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import gui_app, FontWeight
from openpilot.system.ui.widgets.label import UnifiedLabel
from openpilot.system.ui.widgets.scroller import NavScroller

STATUS_COLORS = {
  "online": rl.Color(105, 228, 137, 255),
  "neutral": rl.Color(156, 163, 175, 255),
  "fault": rl.Color(255, 107, 107, 255),
}
STATUS_TEXT_GRAY = rl.Color(170, 170, 170, 255)


def _status_parts(value):
  """Classify explicit status states; do not infer health from raw values."""
  if value.startswith("Fault:"):
    return "Fault", value[len("Fault:"):].strip(), "fault", True
  if value == "Fault reported":
    return "Fault", "Reported", "fault", True
  state, _, detail = value.partition(" / ")
  if state == "Online":
    return state, detail, "online", True
  if state == "Fault":
    return state, detail, "fault", True
  if state in ("Offline", "Unknown", "Disabled", "Enabled", "Off"):
    return state, detail, "neutral", True
  if state == "On":
    return state, detail, "online", True
  if state in ("overheated", "critical"):
    return state.capitalize(), "", "fault", True
  if state == "ok":
    return "OK", "", "online", True
  # Storage percentages, network types, and other raw measurements are informational.
  return value, "", "neutral", False


class StatusTile(BigButton):
  def __init__(self, label, value_fn):
    super().__init__(label, "Unknown", scroll=True)
    self._value_fn = value_fn
    self.set_enabled(False)
    self._name_label = UnifiedLabel(label, font_size=36, font_weight=FontWeight.ROMAN,
                                    text_color=STATUS_TEXT_GRAY, scroll=True, wrap_text=False)
    self._status_label = UnifiedLabel("Unknown", font_size=40, font_weight=FontWeight.BOLD,
                                      text_color=STATUS_COLORS["neutral"], wrap_text=False)
    self._status_detail = UnifiedLabel("", font_size=27, font_weight=FontWeight.ROMAN,
                                       text_color=STATUS_TEXT_GRAY, wrap_text=False)

  def _update_state(self):
    super()._update_state()
    try:
      value = self._value_fn()
    except (AttributeError, KeyError, TypeError, ValueError):
      value = "Unknown"
    if not isinstance(value, str) or not value:
      value = "Unknown"
    if self.get_value() != value:
      self.set_value(value)

  def _render(self, _):
    state, detail, tone, is_status = _status_parts(self.get_value())
    color = STATUS_COLORS[tone]
    rect = self._rect
    # Passive status tile only; existing click/alert guards remain unchanged.
    rl.draw_rectangle_rounded(rect, 0.4, 10, rl.Color(16, 18, 22, 255))
    rl.draw_rectangle_rounded_lines_ex(rect, 0.4, 10, 3.0, color)
    self._status_label.set_text(state)
    self._status_label.set_font_weight(FontWeight.BOLD if is_status else FontWeight.ROMAN)
    self._status_label.set_color(color if is_status else STATUS_TEXT_GRAY)
    self._status_detail.set_text(detail)

    x = rect.x + self.LABEL_HORIZONTAL_PADDING
    y = rect.y + 15
    width = self._width_hint()
    bottom = rect.y + rect.height - 15
    # Use measured text height so regular gray labels and details don't overlap.
    for label in (self._name_label, self._status_label, self._status_detail):
      if label is self._status_detail and not detail:
        break
      height = min(label.get_content_height(width) + 4, max(0, bottom - y))
      if height <= 0:
        break
      label.render(rl.Rectangle(x, y, width, height))
      y += height


def _topic(topic):
  return topic_state(ui_state.sm, topic)


def _panda_status():
  state = _topic("pandaStates")
  if state != "Online":
    return state
  pandas = ui_state.sm["pandaStates"]
  if not pandas:
    return "Unknown / no panda"
  faults = [str(fault) for panda in pandas for fault in panda.faults]
  if faults:
    return f"Fault: {faults[0]}" + (f" (+{len(faults)-1})" if len(faults) > 1 else "")
  if any(p.heartbeatLost or str(p.faultStatus) != "none" for p in pandas):
    return "Fault reported"
  return "Online / no reported faults"


def _manager_status():
  state = _topic("managerState")
  if state != "Online":
    return state
  stopped = [p.name for p in ui_state.sm["managerState"].processes if p.shouldBeRunning and not p.running]
  if stopped:
    return f"Fault: {stopped[0]}" + (f" (+{len(stopped)-1})" if len(stopped) > 1 else "")
  return "Online / no expected process stopped"


def _device_value(field, format_value):
  if _topic("deviceState") != "Online":
    return "Unknown"
  return format_value(getattr(ui_state.sm["deviceState"], field))


def _gps_status():
  external, internal = _topic("gpsLocationExternal"), _topic("gpsLocation")
  if "Online" in (external, internal):
    return "Online / receiving data"
  if "Fault / invalid" in (external, internal):
    return "Fault / invalid"
  if "Offline / stale" in (external, internal):
    return "Offline / stale"
  return "Unknown / no data"


def _firehose_status():
  """Mirror the original Firehose network-status indicator without writes or API calls."""
  if _topic("deviceState") != "Online":
    return "Unknown"
  state = ui_state.sm["deviceState"]
  return "On" if not state.networkMetered and state.networkType != 0 else "Off"


def _parked_stream(topic):
  # Only inspect the existing UI subscription. Most driving streams stop offroad.
  sm = ui_state.sm
  if not parked_state_allowed(sm, ui_state.started, ui_state.ignition, ui_state.engaged):
    return "Unknown / parked check required"
  status = _topic(topic)
  if status == "Online":
    return "Online / recent sample only"
  if status == "Fault / invalid":
    return status
  return "Unknown / no fresh data offroad"


class StatusLayout(NavScroller):
  def __init__(self):
    super().__init__()
    self._scroller.add_widgets([
      StatusTile("Device", lambda: _topic("deviceState")),
      StatusTile("Panda", _panda_status),
      StatusTile("Manager", _manager_status),
      StatusTile("Road camera data", lambda: _topic("roadCameraState")),
      StatusTile("Wide camera data", lambda: _topic("wideRoadCameraState")),
      StatusTile("Driver camera model", lambda: _topic("driverStateV2")),
      StatusTile("Driver monitoring", lambda: _parked_stream("driverMonitoringState")),
      StatusTile("Calibration data", lambda: _parked_stream("liveCalibration")),
      StatusTile("Driving model", lambda: _parked_stream("modelV2")),
      StatusTile("Lead estimates", lambda: _parked_stream("radarState")),
      StatusTile("Longitudinal plan", lambda: _parked_stream("longitudinalPlan")),
      StatusTile("Selfdrive data", lambda: _parked_stream("selfdriveState")),
      StatusTile("Vehicle data", lambda: _topic("carState")),
      StatusTile("GPS data", _gps_status),
      StatusTile("Storage free", lambda: _device_value("freeSpacePercent", lambda v: f"{v:.1f}%")),
      StatusTile("Thermal status", lambda: _device_value("thermalStatus", str)),
      StatusTile("Network type", lambda: _device_value("networkType", str)),
      StatusTile("Firehose", _firehose_status),
      StatusTile("SunnyLink", lambda: "Enabled / backend unknown" if ui_state.sunnylink_enabled else "Disabled"),
    ])


class AlertsLayout(NavScroller):
  def __init__(self):
    super().__init__()
    self._preview = None
    self._stopping = False
    self._preview_deadline = 0.0
    self._message = BigButton("Audio preview", "Ignition off required")
    self._message.set_enabled(False)
    self._scroller.add_widget(self._message)
    for label, filename in REVIEW_ALERTS:
      button = BigButton(label, REVIEW_SOURCE[label], scroll=True)
      button.set_enabled(lambda: self._allowed() and self._preview is None)
      button.set_click_callback(lambda file_name=filename: self._play(file_name))
      self._scroller.add_widget(button)

    stop = BigButton("Stop", "End preview")
    stop.set_enabled(lambda: self._preview is not None)
    stop.set_click_callback(self._stop)
    self._scroller.add_widget(stop)

    # This also runs during nav transitions; stop a preview if ignition or
    # telemetry changes even while the page is no longer rendering.
    gui_app.add_nav_stack_tick(self._tick)

  def _allowed(self):
    return gui_app.get_active_widget() is self and preview_allowed(
      ui_state.sm, ui_state.started, ui_state.ignition, ui_state.engaged)

  def _play(self, filename):
    if not self._allowed() or self._preview is not None or filename not in REVIEW_FILENAMES:
      return
    try:
      self._preview = subprocess.Popen(
        [sys.executable, "-m", "openpilot.selfdrive.ui.sunnypilot.mici.layouts.acpilot_alert_audio",
         filename, str(os.getpid())],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
      self._stopping = False
      self._preview_deadline = time.monotonic() + 7.5
      self._message.set_value("Playing test sound")
    except OSError:
      self._message.set_value("Playback unavailable")

  def _stop(self):
    if self._preview is not None and self._preview.poll() is None and not self._stopping:
      try:
        self._preview.kill()
      except ProcessLookupError:
        pass
      self._stopping = True

  def _tick(self):
    if self._preview is not None:
      if not self._allowed() or time.monotonic() >= self._preview_deadline:
        self._stop()
      result = self._preview.poll()
      if result is not None:
        self._message.set_value("Preview stopped" if self._stopping else ("Preview complete" if result == 0 else "Playback unavailable"))
        self._preview = None
        self._stopping = False
    elif not self._allowed():
      if self._message.get_value() != "Ignition off required":
        self._message.set_value("Ignition off required")
    elif self._message.get_value() == "Ignition off required":
      self._message.set_value("Select a sound to test")

  def show_event(self):
    super().show_event()
    self._message.set_value("Select a sound to test" if self._allowed() else "Ignition off required")

  def hide_event(self):
    self._stop()
    super().hide_event()


class TestLayout(NavScroller):
  def __init__(self):
    super().__init__()
    status = StatusLayout()
    alerts = AlertsLayout()
    status_button = BigButton("Status", "Read-only system state")
    status_button.set_click_callback(lambda: gui_app.push_widget(status))
    alerts_button = BigButton("Alerts", "Audition review sounds")
    alerts_button.set_click_callback(lambda: gui_app.push_widget(alerts))
    self._scroller.add_widgets([status_button, alerts_button])
