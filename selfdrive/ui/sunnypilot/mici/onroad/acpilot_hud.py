"""ACpilot supplemental, read-only MICI HUD.

No vehicle commands, Params writes, alert suppression or modification to
engagement, torque or driver-monitoring state. Existing alert and HUD
renderers always follow this overlay. Unknown/invalid state fails closed.
"""
import math
import time

import pyray as rl
from cereal import log
from openpilot.selfdrive.ui.ui_state import UIStatus
from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.lib.text_measure import measure_text_cached


DIRECTIONS = (
  "N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
  "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW",
)


def _fresh(sm, service, started_frame, now, max_age=0.5):
  """Require new, alive, valid telemetry from this drive."""
  try:
    return (sm.recv_frame[service] > started_frame and
            sm.alive[service] and sm.valid[service] and
            0 <= now - sm.recv_time[service] <= max_age)
  except (AttributeError, KeyError, TypeError, ValueError):
    return False


def _clear_view(state, alert, bsm, now):
  """Avoid optional overlays whenever native warnings might need the view."""
  if not state.started or alert is not None or bsm:
    return False
  sm = state.sm
  if not all(_fresh(sm, topic, state.started_frame, now)
             for topic in ("selfdriveState", "carState")):
    return False
  try:
    ss, cs = sm["selfdriveState"], sm["carState"]
    return (ss.alertSize == 0 and not cs.leftBlindspot and not cs.rightBlindspot
            and not cs.leftBlinker and not cs.rightBlinker)
  except (AttributeError, KeyError, TypeError, ValueError):
    return False


def _fully_disengaged(state, now):
  """Check authoritative read-only state, including independent MADS steering."""
  if not state.started or state.status != UIStatus.DISENGAGED:
    return False
  sm = state.sm
  if not all(_fresh(sm, topic, state.started_frame, now)
             for topic in ("selfdriveState", "selfdriveStateSP", "carControl")):
    return False
  try:
    ss, sp, cc = sm["selfdriveState"], sm["selfdriveStateSP"], sm["carControl"]
    return (ss.state == log.SelfdriveState.OpenpilotState.disabled and
            not state.engaged and not ss.enabled and not sp.mads.enabled and
            not cc.enabled and not cc.latActive and not cc.longActive)
  except (AttributeError, KeyError, TypeError, ValueError):
    return False


def _vision_dm_inactive(state, now):
  """An X means the vision policy is inactive, not all monitoring is off."""
  sm = state.sm
  if state.always_on_dm or not _fresh(sm, "driverMonitoringState", state.started_frame, now):
    return False
  try:
    dm = sm["driverMonitoringState"]
    return (not dm.alwaysOn and not dm.lockout and dm.alertLevel == 0 and
            dm.activePolicy == log.DriverMonitoringState.MonitoringPolicy.wheeltouch)
  except (AttributeError, KeyError, TypeError, ValueError):
    return False


def _gps_course(state, now):
  """GPS course over ground, not a magnetic compass or standstill heading."""
  sm = state.sm
  for topic in ("gpsLocationExternal", "gpsLocation"):
    if not _fresh(sm, topic, state.started_frame, now, max_age=2.0):
      continue
    try:
      gps = sm[topic]
      bearing = float(gps.bearingDeg)
      accuracy = float(gps.bearingAccuracyDeg)
      speed = float(gps.speed)
      if (not gps.hasFix or not all(map(math.isfinite, (bearing, accuracy, speed))) or
          not 0 <= bearing < 360 or not 0 < accuracy <= 20 or speed < 2.0):
        continue
      degrees = int(math.floor(bearing + 0.5)) % 360
      sector = int(math.floor((bearing + 11.25) / 22.5)) % len(DIRECTIONS)
      return DIRECTIONS[sector], f"{degrees:03d}°"
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
      continue
  return None


class ACpilotHud:
  def __init__(self):
    self._font_bold = gui_app.font(FontWeight.BOLD)
    self._font_regular = gui_app.font(FontWeight.ROMAN)
    # Reuse the same stock textures used by the native MICI HUD.
    self._wheel = gui_app.texture("icons_mici/wheel.png", 50, 50)
    self._dm_person = gui_app.texture("icons_mici/onroad/driver_monitoring/dm_person.png", 52, 52)
    self._dm_background = gui_app.texture("icons_mici/onroad/driver_monitoring/dm_background.png", 60, 60)

  def _text(self, font, text, size, center_x, y, color):
    bounds = measure_text_cached(font, text, size)
    rl.draw_text_ex(font, text, rl.Vector2(center_x - bounds.x / 2, y), size, 0, color)

  def _draw_course(self, rect, course, avoid=None):
    if course is None:
      return
    direction, degrees = course
    width, height = 103, 75
    x, y = rect.x + rect.width - width - 18, rect.y + 12
    if avoid is not None and (x < avoid.x + avoid.width and x + width > avoid.x and
                              y < avoid.y + avoid.height and y + height > avoid.y):
      return  # Never cover the true disengaged message on compact layouts.
    rl.draw_rectangle_rounded(rl.Rectangle(x, y, width, height), 0.25, 8, rl.Color(0, 0, 0, 155))
    self._text(self._font_bold, direction, 23, x + width / 2, y + 3, rl.WHITE)
    self._text(self._font_bold, degrees, 22, x + width / 2, y + 27, rl.WHITE)
    self._text(self._font_regular, "GPS", 12, x + width / 2, y + 55, rl.Color(215, 215, 215, 255))

  def _draw_manual(self, rect, hud, dm_renderer, inactive_camera_dm):
    # Dimming applies to the view below native overlays only; never change
    # the physical screen brightness or the native visual-alert renderer.
    rl.draw_rectangle_rec(rect, rl.Color(0, 0, 0, 42))

    # Fit the centered label to the actual MICI viewport.
    center_x = rect.x + rect.width / 2
    size = 34
    title = "DISENGAGED"
    subtitle = "Manual driving"
    title_size = measure_text_cached(self._font_bold, title, size)
    if title_size.x > rect.width * 0.77:
      size = max(16, int(size * rect.width * 0.77 / title_size.x))
      title_size = measure_text_cached(self._font_bold, title, size)
    subtitle_size = measure_text_cached(self._font_regular, subtitle, 18)
    width = max(title_size.x, subtitle_size.x) + 28
    height = title_size.y + subtitle_size.y + 17
    center_y = rect.y + rect.height * 0.50
    x, y = center_x - width / 2, center_y - height / 2
    label_rect = rl.Rectangle(x, y, width, height)
    rl.draw_rectangle_rounded(label_rect, 0.25, 8, rl.Color(0, 0, 0, 170))
    self._text(self._font_bold, title, size, center_x, y + 6, rl.WHITE)
    self._text(self._font_regular, subtitle, 18, center_x, y + 6 + title_size.y, rl.WHITE)

    # Only add passive, fixed neutral indicators once the original active
    # indicator animations have faded. Never present live torque as inactive.
    grey = rl.Color(172, 172, 172, 225)
    wheel_alpha = getattr(getattr(hud, "_wheel_alpha_filter", None), "x", 255)
    if wheel_alpha <= 5:
      rl.draw_texture_ex(self._wheel, rl.Vector2(rect.x + 21, rect.y + rect.height - 14 - self._wheel.height),
                         0.0, 1.0, grey)

    torque_bar = getattr(hud, "_torque_bar", None)
    bar_alpha = getattr(getattr(torque_bar, "_torque_line_alpha_filter", None), "x", 1)
    if bar_alpha <= 0.02:
      bar_width = min(220, rect.width * 0.32)
      y_bar = rect.y + rect.height - 29
      bar_x = center_x + 8 - bar_width / 2
      rl.draw_rectangle_rounded(rl.Rectangle(bar_x, y_bar, bar_width, 6), 1.0, 8, grey)
      rl.draw_circle(int(center_x + 8), int(y_bar + 3), 5, rl.Color(195, 195, 195, 255))

    # Gray icon + red X denotes vision policy inactive. This is cosmetic only;
    # wheel-touch monitoring and original monitoring alerts remain untouched.
    dm_alpha = getattr(getattr(dm_renderer, "_fade_filter", None), "x", 1)
    dx, dy = rect.x + 16, rect.y + 10
    if inactive_camera_dm and dm_alpha <= 0.03 and (x > dx + 60 or y > dy + 60):
      rl.draw_texture_ex(self._dm_background, rl.Vector2(dx, dy), 0.0, 1.0, rl.Color(170, 170, 170, 175))
      rl.draw_texture_ex(self._dm_person, rl.Vector2(dx + 4, dy + 4), 0.0, 1.0, grey)
      red = rl.Color(255, 64, 64, 255)
      rl.draw_line_ex(rl.Vector2(dx + 41, dy + 40), rl.Vector2(dx + 56, dy + 55), 4, red)
      rl.draw_line_ex(rl.Vector2(dx + 56, dy + 40), rl.Vector2(dx + 41, dy + 55), 4, red)
    return label_rect

  def render(self, rect, state, alert, hud, dm_renderer):
    # Fail closed on small or interrupted camera layouts.
    if rect.width < 360 or rect.height < 180:
      return
    now = time.monotonic()
    bsm = hud._has_blind_spot_detected()
    if not _clear_view(state, alert, bsm, now):
      return

    label_rect = None
    if _fully_disengaged(state, now):
      label_rect = self._draw_manual(rect, hud, dm_renderer, _vision_dm_inactive(state, now))
    # Retain the GPS direction during ordinary engaged views; no change to
    # the native rainbow path, control mode, or existing status indicators.
    self._draw_course(rect, _gps_course(state, now), avoid=label_rect)
