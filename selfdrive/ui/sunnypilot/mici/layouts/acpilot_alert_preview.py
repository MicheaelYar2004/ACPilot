"""Parked, explicitly simulated visual/audio preview, separate from live HUD.

No alert events, vehicle commands, fake engagement states, Params writes,
or replacement of the original alert renderer.
"""
import os
import subprocess
import sys
import time

import pyray as rl
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.ui.mici.widgets.button import BigButton
from openpilot.selfdrive.ui.sunnypilot.mici.layouts.acpilot_test import StatusLayout
from openpilot.selfdrive.ui.sunnypilot.mici.layouts.acpilot_test_helpers import REVIEW_ALERTS, preview_allowed
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.lib.text_measure import measure_text_cached
from openpilot.system.ui.widgets.nav_widget import NavWidget
from openpilot.system.ui.widgets.scroller import NavScroller


# Representative demonstration messages, not an event-to-alert production map.
EXAMPLES = {
  "Engage": ("Engagement", "Assistance started", "normal"),
  "Disengage": ("Disengagement", "Manual driving", "normal"),
  "Engagement refused": ("Unavailable", "Engagement refused", "caution"),
  "General notification": ("Notification", "General notification", "normal"),
  "Steering unavailable": ("Steering unavailable", "Temporary limitation", "caution"),
  "Steering limit": ("Take control", "Steering limit", "caution"),
  "Soft takeover": ("Take control", "Assistance ending", "caution"),
  "Emergency takeover": ("Take control immediately", "Emergency takeover", "critical"),
  "Driver distracted": ("Pay attention", "Driver attention", "caution"),
  "Green light": ("Green light", "Notification only", "normal"),
  "Speed-limit confirm": ("Speed limit", "Confirmation", "normal"),
  "Speed-limit adjust": ("Speed limit", "Adjustment", "normal"),
  "Lane departure": ("Lane departure", "Warning", "caution"),
}

COLORS = {
  "normal": (53, 59, 67),
  "caution": (180, 72, 0),
  "critical": (195, 0, 22),
}


def _parked():
  return not (ui_state.started or ui_state.ignition or ui_state.engaged)


class AlertSimulationLayout(NavWidget):
  """Full-screen synthetic road scene; never the live camera/alert pipeline."""
  def __init__(self, allowed):
    super().__init__()
    self._allowed = allowed
    self._selection = None
    self._preview = None
    self._deadline = 0.0
    self._phase = "idle"
    self._bold = gui_app.font(FontWeight.BOLD)
    self._regular = gui_app.font(FontWeight.ROMAN)
    self.set_click_callback(self._close)

  @property
  def busy(self):
    return self._preview is not None

  def select(self, label, filename):
    if not self._allowed() or self.busy or (label, filename) not in REVIEW_ALERTS:
      return
    self._selection = (label, filename)
    gui_app.push_widget(self)

  def show_event(self):
    super().show_event()
    self._phase = "preparing"
    self._deadline = time.monotonic() + 2.0
    self.set_shown_callback(self._start)

  def _start(self):
    if (self._phase != "preparing" or not self._allowed() or self.busy
        or gui_app.get_active_widget() is not self or self.is_dismissing):
      return
    try:
      self._preview = subprocess.Popen(
        [sys.executable, "-m",
         "openpilot.selfdrive.ui.sunnypilot.mici.layouts.acpilot_alert_audio", self._selection[1], str(os.getpid())],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
      self._deadline = time.monotonic() + 7.5
      self._phase = "playing"
    except OSError:
      self._phase = "unavailable"

  def stop(self):
    if self._preview is not None and self._preview.poll() is None:
      try:
        self._preview.kill()
      except ProcessLookupError:
        pass
    if self._phase in ("playing", "preparing"):
      self._phase = "stopped"

  def tick(self):
    if self._phase in ("preparing", "playing"):
      if (not self._allowed() or gui_app.get_active_widget() is not self
          or self.is_dismissing or time.monotonic() >= self._deadline):
        self.stop()
    if self._preview is not None:
      result = self._preview.poll()
      if result is not None:
        self._preview = None
        if self._phase == "playing":
          self._phase = "complete" if result == 0 else "unavailable"

  def _close(self):
    self.stop()
    if gui_app.get_active_widget() is self:
      gui_app.pop_widget()

  def hide_event(self):
    self.stop()
    self.set_shown_callback(None)
    super().hide_event()

  def _line(self, text, y, size, color, bold=False):
    font = self._bold if bold else self._regular
    rect = self._rect
    size = max(1, int(min(size * rect.height / 240, rect.height * 0.17)))
    bounds = measure_text_cached(font, text, size)
    if bounds.x > rect.width * 0.91:
      size = max(1, int(size * rect.width * 0.91 / bounds.x))
      bounds = measure_text_cached(font, text, size)
    rl.draw_text_ex(font, text, rl.Vector2(rect.x + (rect.width - bounds.x) / 2,
                    rect.y + y * rect.height), size, 0, color)

  def _render(self, _):
    r = self._rect
    rl.draw_rectangle_rec(r, rl.Color(11, 14, 18, 255))
    self._line("TEST MODE", .08, 26, rl.Color(255, 219, 95, 255), True)
    self._line("SIMULATED ALERT", .21, 15, rl.WHITE)
    # Re-check guard before painting any demonstration alert, even during a transition.
    if (not self._allowed() or self.is_dismissing
        or gui_app.get_active_widget() is not self):
      self._line("TEST STOPPED", .43, 28, rl.WHITE, True)
      return

    if self._selection is not None and self._phase == "playing":
      title, detail, tone = EXAMPLES[self._selection[0]]
      # Abstract road background, not the live camera or an engaged indicator.
      def pt(x, y):
        return rl.Vector2(r.x + r.width * x, r.y + r.height * y)
      gray = rl.Color(70, 78, 86, 255)
      rl.draw_line_ex(pt(.12, .87), pt(.43, .31), 3, gray)
      rl.draw_line_ex(pt(.88, .87), pt(.57, .31), 3, gray)
      rl.draw_line_ex(pt(.50, .31), pt(.50, .88), 2, gray)
      rl.draw_rectangle_rounded(rl.Rectangle(r.x + r.width * .035, r.y + r.height * .32,
                                            r.width * .93, r.height * .45), .16, 8,
                                rl.Color(*COLORS[tone], 255))
      self._line(title, .39, 30, rl.WHITE, True)
      self._line(detail, .59, 19, rl.WHITE)
      self._line("TAP TO STOP", .87, 18, rl.WHITE, True)
    else:
      labels = {"preparing": "Preparing test...", "complete": "TEST COMPLETE",
                "unavailable": "Playback unavailable", "stopped": "TEST STOPPED"}
      self._line(labels.get(self._phase, "TEST STOPPED"), .41, 26, rl.WHITE, True)
      self._line("Tap to return", .82, 18, rl.WHITE)


class ParkedQuickTestLayout(NavScroller):
  def __init__(self, base, blocked, show_real_alerts, show_home):
    super().__init__()
    self._base = base
    self._blocked = blocked
    self._show_real_alerts = show_real_alerts
    self._show_home = show_home
    self._status = StatusLayout()
    self._list = NavScroller()
    self._simulation = AlertSimulationLayout(self._allowed)

    status = BigButton("Status", "Read-only system state")
    status.set_click_callback(lambda: self._open(self._status))
    alerts = BigButton("Alert Test", "Visual + sound", scroll=True)
    alerts.set_enabled(lambda: self._allowed() and not self._simulation.busy)
    alerts.set_click_callback(lambda: self._open(self._list, test=True))
    self._scroller.add_widgets([status, alerts])

    note = BigButton("TEST MODE", "Ignition off only", scroll=True)
    note.set_enabled(False)
    self._list._scroller.add_widget(note)
    for label, filename in REVIEW_ALERTS:
      button = BigButton(label, "Test", scroll=True)
      button.set_enabled(lambda: self._allowed() and not self._simulation.busy)
      button.set_click_callback(lambda l=label, f=filename: self._choose(l, f))
      self._list._scroller.add_widget(button)

    gui_app.add_nav_stack_tick(self._tick)

  def _allowed(self):
    try:
      return (_parked() and preview_allowed(ui_state.sm, ui_state.started,
              ui_state.ignition, ui_state.engaged) and not self._blocked())
    except Exception:
      return False

  def _open(self, widget, test=False):
    if gui_app.get_active_widget() is self and _parked() and (not test or self._allowed()):
      gui_app.push_widget(widget)

  def _choose(self, label, filename):
    if gui_app.get_active_widget() is self._list and self._allowed():
      self._simulation.select(label, filename)

  def _tick(self):
    try:
      self._simulation.tick()
      if not any(gui_app.widget_in_stack(w) for w in (self, self._status, self._list, self._simulation)):
        return
      # Status remains readable while parked even when faults are reported.
      testing = gui_app.widget_in_stack(self._list) or gui_app.widget_in_stack(self._simulation)
      if not _parked() or (testing and not self._allowed()):
        self._simulation.stop()
        if gui_app.widget_in_stack(self._base):
          gui_app.pop_widgets_to(self._base, instant=True)
          if _parked() and self._blocked():
            self._show_real_alerts()
          elif _parked():
            self._show_home()
    except Exception:
      self._simulation.stop()
      cloudlog.exception("ACpilot parked quick test stopped")
      if gui_app.widget_in_stack(self._base) and any(gui_app.widget_in_stack(w)
          for w in (self, self._status, self._list, self._simulation)):
        gui_app.pop_widgets_to(self._base, instant=True)
        if _parked():
          self._show_home()
