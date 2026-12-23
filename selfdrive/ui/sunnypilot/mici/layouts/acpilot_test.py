"""Draft Mici Test menu: read-only telemetry and parked audio auditions.

This page uses separate review assets, never changes the driving-alert map,
and does not simulate a driving event.
"""
import subprocess
import sys
import pyray as rl
from pathlib import Path

from openpilot.common.basedir import BASEDIR
from openpilot.selfdrive.ui.mici.widgets.button import BigButton
from openpilot.selfdrive.ui.sunnypilot.mici.layouts.acpilot_test_helpers import REVIEW_ALERTS, preview_allowed, status_tone, topic_state
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.widgets.scroller import NavScroller

REVIEW_DIR = Path(BASEDIR) / "selfdrive/assets/sounds"



STATUS_COLORS = {
  "online": rl.Color(105, 228, 137, 255),
  "neutral": rl.Color(156, 163, 175, 255),
  "fault": rl.Color(255, 107, 107, 255),
}


class StatusTile(BigButton):
  def __init__(self, label, value_fn):
    super().__init__(label, "Unknown", scroll=True)
    self._value_fn = value_fn
    self.set_enabled(False)

  def _update_state(self):
    super()._update_state()
    try:
      value = self._value_fn()
    except (AttributeError, KeyError, TypeError, ValueError):
      value = "Unknown"
    if self.get_value() != value:
      self.set_value(value)

  def _render(self, _):
    # Passive tile: a solid colored outer shape gives a visible outline.
    # Do not use BigButton's disabled-text tint, which obscures state colors.
    color = STATUS_COLORS[status_tone(self.get_value())]
    rect = self._rect
    inset = 4
    rl.draw_rectangle_rounded(rect, 0.4, 10, color)
    inner = rl.Rectangle(rect.x + inset, rect.y + inset,
                         max(0, rect.width - 2 * inset), max(0, rect.height - 2 * inset))
    rl.draw_rectangle_rounded(inner, 0.4, 10, rl.Color(16, 18, 22, 255))

    self._label.set_color(color)
    self._sub_label.set_color(color)
    label_x = rect.x + self.LABEL_HORIZONTAL_PADDING
    label_y = rect.y + self.LABEL_VERTICAL_PADDING
    width = self._width_hint()
    label_rect = rl.Rectangle(label_x, label_y, width, rect.height - 2 * self.LABEL_VERTICAL_PADDING)
    self._label.render(label_rect)
    if self.value:
      value_y = label_y + self._label.get_content_height(width)
      value_h = max(0, rect.y + rect.height - self.LABEL_VERTICAL_PADDING - value_y)
      self._sub_label.render(rl.Rectangle(label_x, value_y, width, value_h))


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


class StatusLayout(NavScroller):
  def __init__(self):
    super().__init__()
    self._scroller.add_widgets([
      StatusTile("Device", lambda: _topic("deviceState")),
      StatusTile("Panda", _panda_status),
      StatusTile("Manager", _manager_status),
      StatusTile("Road camera data", lambda: _topic("roadCameraState")),
      StatusTile("Wide camera data", lambda: _topic("wideRoadCameraState")),
      StatusTile("Driver monitoring data", lambda: _topic("driverStateV2")),
      StatusTile("Vehicle data", lambda: _topic("carState")),
      StatusTile("GPS data", _gps_status),
      StatusTile("Storage free", lambda: _device_value("freeSpacePercent", lambda v: f"{v:.1f}%")),
      StatusTile("Thermal status", lambda: _device_value("thermalStatus", str)),
      StatusTile("Network type", lambda: _device_value("networkType", str)),
      StatusTile("SunnyLink", lambda: "Enabled / backend unknown" if ui_state.sunnylink_enabled else "Disabled"),
    ])


class AlertsLayout(NavScroller):
  def __init__(self):
    super().__init__()
    self._preview = None
    self._stopping = False
    self._message = BigButton("Audio preview", "Enable Offroad Mode")
    self._message.set_enabled(False)
    self._scroller.add_widget(self._message)
    for label, filename in REVIEW_ALERTS:
      button = BigButton(label, "Test", scroll=True)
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
      ui_state.sm, ui_state.started, ui_state.ignition, ui_state.engaged,
      offroad_mode=ui_state.always_offroad)

  def _blocked_message(self):
    if not ui_state.always_offroad:
      return "Enable Offroad Mode"
    if ui_state.started or ui_state.ignition or ui_state.engaged:
      return "Ignition off required"
    return "Waiting for safe state"

  def _play(self, filename):
    if not self._allowed() or self._preview is not None:
      return
    try:
      self._preview = subprocess.Popen(
        [sys.executable, "-m", "openpilot.selfdrive.ui.sunnypilot.mici.layouts.acpilot_audio_preview",
         str(REVIEW_DIR / filename)],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
      self._stopping = False
      self._message.set_value("Playing review sound")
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
      if not self._allowed():
        self._stop()
      result = self._preview.poll()
      if result is not None:
        self._message.set_value("Preview stopped" if self._stopping else ("Preview complete" if result == 0 else "Playback unavailable"))
        self._preview = None
        self._stopping = False
    elif not self._allowed():
      reason = self._blocked_message()
      if self._message.get_value() != reason:
        self._message.set_value(reason)
    elif self._message.get_value() in ("Enable Offroad Mode", "Ignition off required", "Waiting for safe state"):
      self._message.set_value("Select a sound to test")

  def show_event(self):
    super().show_event()
    self._message.set_value("Select a sound to test" if self._allowed() else self._blocked_message())

  def hide_event(self):
    self._stop()
    super().hide_event()

