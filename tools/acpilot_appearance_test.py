"""Offline tests of the actual v1.0 ACpilot renderer methods, without a GPU.

These test display state and input handling, not vehicle safety or rendering.
"""
import ast
import math
from pathlib import Path
from types import SimpleNamespace as NS
import unittest

ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / "openpilot/selfdrive/ui/mici/onroad"


def load_methods(file, class_name, names, namespace):
  tree = ast.parse((UI / file).read_text())
  cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == class_name)
  cls.body = [node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name in names]
  assert len(cls.body) == len(names)
  cls.bases = []
  cls.keywords = []
  cls.decorator_list = []
  module = ast.Module(body=[cls], type_ignores=[])
  exec(compile(ast.fix_missing_locations(module), str(UI / file), "exec"), namespace)
  return namespace[class_name]()


class AppearanceTests(unittest.TestCase):
  def setUp(self):
    self.drawn = []
    self.gps = NS(hasFix=True, bearingDeg=90.0, speed=12.0, bearingAccuracyDeg=5.0)
    self.cs = NS(leftBlinker=True, rightBlinker=False, leftBlindspot=True, rightBlindspot=False)
    self.messages = {"gpsLocationExternal": self.gps, "gpsLocation": self.gps,
                     "carState": self.cs, "carParams": NS(enableBsm=True)}
    topics = tuple(self.messages)

    class SM(dict):
      pass

    self.sm = SM(self.messages)
    self.sm.alive = dict.fromkeys(topics, True)
    self.sm.valid = dict.fromkeys(topics, True)
    self.sm.recv_time = dict.fromkeys(topics, 99.9)
    self.received = dict.fromkeys(topics, True)
    self.state = NS(sm=self.sm, received_since_started=lambda topic: self.received[topic],
                    acpilot_compass=True, acpilot_turn_signals=True, acpilot_blind_spot=True)
    self.rect = NS(x=0, y=0, width=1024, height=600)
    self.namespace = {"ui_state": self.state, "time": NS(monotonic=lambda: 100.0),
                      "np": NS(isfinite=math.isfinite), "gui_app": NS(font=lambda _: None),
                      "FontWeight": NS(BOLD=1),
                      "rl": NS(Rectangle=object, Vector2=lambda x, y: NS(x=x, y=y),
                               Color=lambda *v: v, WHITE="white", BLACK="black",
                               measure_text_ex=lambda *a: NS(x=100),
                               draw_text_ex=lambda font, label, *args: self.drawn.append(label))}
    self.view = load_methods("augmented_road_view.py", "AugmentedRoadView",
                             ("_acpilot_fresh", "_render_acpilot_compass", "_render_acpilot_indicators"),
                             self.namespace)

  def test_valid_compass_and_wrap(self):
    self.view._render_acpilot_compass(self.rect)
    self.assertEqual(set(self.drawn), {"E 090°"})
    self.drawn.clear()
    self.gps.bearingDeg = 359.9
    self.view._render_acpilot_compass(self.rect)
    self.assertEqual(set(self.drawn), {"N 000°"})

  def test_invalid_or_unreliable_compass(self):
    for attr, invalid in (("hasFix", False), ("speed", 0.0), ("bearingDeg", -1.0),
                          ("bearingDeg", float("nan")), ("bearingAccuracyDeg", 21.0)):
      old = getattr(self.gps, attr)
      setattr(self.gps, attr, invalid)
      self.view._render_acpilot_compass(self.rect)
      self.assertEqual(self.drawn, [])
      setattr(self.gps, attr, old)
    self.state.acpilot_compass = False
    self.view._render_acpilot_compass(self.rect)
    self.assertEqual(self.drawn, [])

  def test_stale_or_previous_drive_telemetry(self):
    for topic in self.sm.recv_time:
      self.sm.recv_time[topic] = 90.0
    self.view._render_acpilot_compass(self.rect)
    self.view._render_acpilot_indicators(self.rect)
    self.assertEqual(self.drawn, [])
    self.sm.recv_time = dict.fromkeys(self.sm.recv_time, 99.9)
    self.received = dict.fromkeys(self.received, False)
    self.view._render_acpilot_compass(self.rect)
    self.view._render_acpilot_indicators(self.rect)
    self.assertEqual(self.drawn, [])

  def test_positive_indicators_only(self):
    self.view._render_acpilot_indicators(self.rect)
    self.assertEqual(set(self.drawn), {"L TURN", "L BSM"})
    self.drawn.clear()
    self.cs.leftBlinker = False
    self.cs.leftBlindspot = False
    self.view._render_acpilot_indicators(self.rect)
    self.assertEqual(self.drawn, [])

  def test_no_blindspot_claim_without_capability_or_preference(self):
    self.sm["carParams"].enableBsm = False
    self.view._render_acpilot_indicators(self.rect)
    self.assertEqual(set(self.drawn), {"L TURN"})
    self.drawn.clear()
    self.state.acpilot_turn_signals = False
    self.sm["carParams"].enableBsm = True
    self.state.acpilot_blind_spot = False
    self.view._render_acpilot_indicators(self.rect)
    self.assertEqual(self.drawn, [])

  def test_critical_alert_always_hides_torque_bar(self):
    hud = load_methods("hud_renderer.py", "HudRenderer", ("set_torque_bar_hidden",), self.namespace)
    values = []
    hud._torque_bar = NS(set_hidden=values.append)
    self.state.acpilot_torque_bar = True
    hud.set_torque_bar_hidden(True)
    hud.set_torque_bar_hidden(False)
    self.state.acpilot_torque_bar = False
    hud.set_torque_bar_hidden(False)
    self.assertEqual(values, [True, False, True])

  def test_rainbow_is_not_used_for_override_or_long_control(self):
    class Points:
      size = 1
      def __add__(self, other):
        return self

    colors = []
    self.namespace.update(UIStatus=NS(ENGAGED=1, OVERRIDE=2), STOCK_PATH_GRADIENT="stock",
                          ACPILOT_RAINBOW_PATH="rainbow", _faded=lambda gradient, alpha: gradient,
                          draw_polygon=lambda *a, gradient=None: colors.append(gradient))
    model = load_methods("model_renderer.py", "ModelRenderer", ("_draw_path",), self.namespace)
    model._path = NS(projected_points=Points())
    model._rect, model._visible = self.rect, 1.0
    model._draw_offset = lambda: 0
    model._path_gradient = NS(colors=[1, 2])
    self.state.has_longitudinal_control = False
    self.state.acpilot_rainbow = True
    self.state.status = 1
    model._draw_path()
    self.state.status = 2
    model._draw_path()
    self.state.status = 1
    self.state.acpilot_rainbow = False
    model._draw_path()
    self.state.acpilot_rainbow = True
    self.state.has_longitudinal_control = True
    model._draw_path()
    self.assertEqual(colors, ["rainbow", "stock", "stock", model._path_gradient])

  def test_defaults_and_recording_consent(self):
    keys = (ROOT / "openpilot/common/params_keys.h").read_text()
    for key in ("Compass", "RainbowMode", "TorqueBar", "ShowTurnSignals", "BlindSpot", "GreenLightAlert", "LeadDepartAlert"):
      self.assertIn(f'{{"{key}", {{PERSISTENT, BOOL, "1"}}}}', keys)
    for key in ("RecordAudio", "RecordFront"):
      self.assertIn(f'{{"{key}", {{PERSISTENT, BOOL}}}}', keys)


if __name__ == "__main__":
  unittest.main(verbosity=2)
