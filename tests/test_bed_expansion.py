import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

import bed_expansion


class FakeGcode:
    error = ValueError

    def __init__(self):
        self.messages = []
        self.scripts = []
        self.raw_messages = []

    def respond_info(self, message):
        self.messages.append(message)

    def run_script_from_command(self, script):
        self.scripts.append(script)

    def respond_raw(self, message):
        self.raw_messages.append(message)


class FakeReactor:
    NOW = 0.
    NEVER = float("inf")

    def __init__(self):
        self.updated_timer = None
        self.current_time = 0.

    def monotonic(self):
        return self.current_time

    def update_timer(self, timer, wake_time):
        self.updated_timer = (timer, wake_time)


class FakeZMesh:
    def __init__(self, probed, profile=None):
        self.probed = probed

    def get_probed_matrix(self):
        return self.probed

    def get_mesh_matrix(self):
        return self.probed

    def get_mesh_params(self):
        return {
            "min_x": 10.,
            "max_x": 20.,
            "min_y": 10.,
            "max_y": 20.,
            "x_count": len(self.probed[0]),
            "y_count": len(self.probed),
            "mesh_x_pps": 0,
            "mesh_y_pps": 0,
            "algo": "direct",
            "tension": .2,
        }

    def build_mesh(self, probed):
        self.probed = probed


class LoadCommand:
    error = ValueError

    def __init__(self, **parameters):
        self.parameters = parameters
        self.messages = []

    def get(self, name, default=None):
        return self.parameters.get(name, default)

    def get_int(self, name, default=None, minval=None):
        value = int(self.parameters.get(name, default))
        if minval is not None and value < minval:
            raise ValueError(name)
        return value

    def respond_info(self, message):
        self.messages.append(message)


class MeshCommand(LoadCommand):
    def get_float(self, name, default=None, above=None):
        value = float(self.parameters[name]) if name in self.parameters else default
        if above is not None and value is not None and value <= above:
            raise ValueError(name)
        return value


class WaitCommand(LoadCommand):
    def get_float(self, name, default=None, above=None, minval=None):
        return float(self.parameters.get(name, default))


class BedExpansionMathTests(unittest.TestCase):
    def test_heatsoak_profiles_must_be_temperature_keyed_json_object(self):
        profiles = bed_expansion.BedExpansion \
            ._load_heatsoak_profiles(
                '{"85":{"heatsoak_time_s":1200}}', ValueError)
        self.assertEqual(profiles["85"]["heatsoak_time_s"], 1200)
        with self.assertRaisesRegex(ValueError, "keys"):
            bed_expansion.BedExpansion \
                ._load_heatsoak_profiles(
                    '{"hot":{"heatsoak_time_s":1200}}', ValueError)

    def test_mesh_delta_preserves_per_point_values(self):
        previous = [[0., .1], [.2, .3]]
        current = [[.02, .09], [.25, .27]]
        delta = bed_expansion.mesh_delta(previous, current)
        self.assertEqual(delta, [
            [.02, -.010000000000000009],
            [.04999999999999999, -.02999999999999997],
        ])

    def test_mesh_delta_rejects_shape_changes(self):
        with self.assertRaisesRegex(ValueError, "row counts"):
            bed_expansion.mesh_delta([[0.]], [[0.], [0.]])
        with self.assertRaisesRegex(ValueError, "column counts"):
            bed_expansion.mesh_delta([[0.]], [[0., 1.]])

    def test_delta_metrics_include_population_stdev_rms_and_max(self):
        metrics = bed_expansion.delta_metrics([
            [.01, -.01],
            [.02, -.02],
        ])
        self.assertAlmostEqual(metrics["mean_delta_mm"], 0.)
        self.assertAlmostEqual(metrics["max_abs_delta_mm"], .02)
        self.assertAlmostEqual(
            metrics["stdev_delta_mm"],
            (.001 / 4.) ** .5,
        )
        self.assertAlmostEqual(
            metrics["rms_delta_mm"],
            (.001 / 4.) ** .5,
        )


class BedExpansionStateTests(unittest.TestCase):
    def make_plugin(self, output_dir):
        plugin = bed_expansion.BedExpansion.__new__(
            bed_expansion.BedExpansion)
        plugin.gcode = FakeGcode()
        plugin.reactor = FakeReactor()
        plugin.timer = object()
        plugin.park_macro = "PARK"
        plugin.rehome_z_before_scan = False
        plugin.measure_home_drift = True
        plugin.home_drift_baseline = None
        plugin.current_home_drift_mm = 0.
        plugin.cumulative_home_drift_mm = 0.
        plugin.relevel_before_scan = False
        plugin.qgl_macro = "QUAD_GANTRY_LEVEL"
        plugin.render_on_finish = False
        plugin.mesh_reject_tolerance = .1
        plugin.mesh_retries = 1
        plugin.max_rejected_meshes_before_fail = 3
        plugin.output_dir = output_dir
        plugin.config_name = "bed_expansion"
        plugin.park_warning_sent = False
        plugin.active = True
        plugin.phase = "scanning"
        plugin.run = {
            "run_id": "run",
            "mode": "calibrate",
            "target_c": 85.,
            "interval_s": 120.,
            "timeout_s": 600.,
            "metric": "max_abs",
            "tolerance_mm": .01,
            "stable_window": 2,
            "created_monotonic": 0.,
        }
        plugin.run_file = os.path.join(output_dir, "run.jsonl")
        plugin.previous_mesh = [[0., 0.], [0., 0.]]
        plugin.latest_metrics = None
        plugin.sample_count = 1
        plugin.stable_count = 1
        plugin.sample_elapsed_times = [10.]
        plugin.last_valid_z_mesh = None
        plugin.last_mesh_rejected = False
        plugin.consecutive_rejected_meshes = 0
        plugin.analysis_started_at = 10.
        plugin.phase_started_at = 10.
        plugin.next_scan_at = 130.
        plugin.last_error = None
        plugin.heatsoak_profiles = {}
        plugin.config_saves = []
        plugin.configfile = SimpleNamespace(
            set=lambda section, option, value: plugin.config_saves.append(
                (section, option, value)))
        plugin._park = lambda: plugin.gcode.scripts.append("PARK")
        plugin._set_bed_target = lambda target: (
            plugin.gcode.scripts.append("M140 S%.3f" % target))
        return plugin

    def test_stable_window_finishes_after_configured_comparisons(self):
        with tempfile.TemporaryDirectory() as output_dir:
            plugin = self.make_plugin(output_dir)
            mesh = FakeZMesh([[.005, -.005], [.009, -.009]])
            plugin.printer = SimpleNamespace(
                lookup_object=lambda name, default=None: (
                    SimpleNamespace(get_mesh=lambda: mesh)
                    if name == "bed_mesh" else default
                ))

            plugin._capture_mesh(20.)

            self.assertFalse(plugin.active)
            self.assertEqual(plugin.phase, "stable")
            self.assertEqual(plugin.stable_count, 2)
            with open(plugin.run_file) as result_file:
                records = [json.loads(line) for line in result_file]
            self.assertEqual(
                records[0]["delta_from_previous"],
                [[.005, -.005], [.009, -.009]],
            )
            self.assertEqual(records[-1]["result"], "stable")
            self.assertIn("M140 S0.000", plugin.gcode.scripts)
            self.assertEqual(
                plugin.config_saves[0][:2],
                ("bed_expansion", "heatsoak_profiles"),
            )
            profile = plugin.heatsoak_profiles["85"]
            self.assertEqual(profile["stable_window"], 2)
            self.assertEqual(profile["stable_window_started_s"], 10.0)

    def test_first_unstable_comparison_resets_stable_window(self):
        with tempfile.TemporaryDirectory() as output_dir:
            plugin = self.make_plugin(output_dir)
            mesh = FakeZMesh([[.011, 0.], [0., 0.]])
            plugin.printer = SimpleNamespace(
                lookup_object=lambda name, default=None: (
                    SimpleNamespace(get_mesh=lambda: mesh)
                    if name == "bed_mesh" else default
                ))

            captured = plugin._capture_mesh(20.)

            self.assertTrue(captured)
            self.assertTrue(plugin.active)
            self.assertEqual(plugin.stable_count, 0)
            self.assertEqual(plugin.phase, "interval")

    def test_large_point_jump_rejects_mesh_and_restores_previous(self):
        with tempfile.TemporaryDirectory() as output_dir:
            plugin = self.make_plugin(output_dir)
            previous_z_mesh = FakeZMesh([[0., 0.], [0., 0.]])
            candidate = FakeZMesh([[.2, 0.], [0., 0.]])
            restored = []
            bed_mesh = SimpleNamespace(
                get_mesh=lambda: candidate,
                set_mesh=lambda mesh: restored.append(mesh),
            )
            plugin.printer = SimpleNamespace(
                lookup_object=lambda name, default=None: (
                    bed_mesh if name == "bed_mesh" else default
                ))
            plugin.last_valid_z_mesh = previous_z_mesh

            accepted = plugin._capture_mesh(20.)

            self.assertFalse(accepted)
            self.assertEqual(restored, [previous_z_mesh])
            self.assertTrue(plugin.last_mesh_rejected)
            self.assertEqual(plugin.stable_count, 0)
            self.assertEqual(plugin.previous_mesh, [[0., 0.], [0., 0.]])
            with open(plugin.run_file) as result_file:
                record = json.loads(result_file.readline())
            self.assertEqual(record["type"], "rejected_sample")
            self.assertIn("maximum point delta", record["reason"])

    def test_scan_cycle_parks_after_rejected_attempt(self):
        with tempfile.TemporaryDirectory() as output_dir:
            plugin = self.make_plugin(output_dir)
            plugin.mesh_retries = 1
            plugin.run.update({
                "mesh_command": "BED_MESH_CALIBRATE",
                "speed": None,
                "probe_count": None,
                "mesh_min": None,
                "mesh_max": None,
            })
            candidate = FakeZMesh([[.2, 0.], [0., 0.]])
            bed_mesh = SimpleNamespace(
                bmc=SimpleNamespace(probe_mgr=SimpleNamespace(
                    probe_helper=SimpleNamespace(speed=100.))),
                get_mesh=lambda: candidate,
                set_mesh=lambda mesh: None,
            )
            plugin.printer = SimpleNamespace(
                lookup_object=lambda name: bed_mesh)
            plugin._perform_mesh_scan = mock.Mock(
                side_effect=lambda attempt: False
                if attempt == 0 else True)

            plugin._start_mesh_scan(10.)

            self.assertEqual(
                plugin.gcode.scripts.count("PARK"), 2)

    def test_missing_park_macro_warns_once(self):
        with tempfile.TemporaryDirectory() as output_dir:
            plugin = self.make_plugin(output_dir)
            plugin.park_macro = None
            plugin._park = (
                bed_expansion.BedExpansion._park.__get__(
                    plugin, bed_expansion.BedExpansion))

            plugin._park()
            plugin._park()

            self.assertEqual(
                plugin.gcode.messages,
                [
                    "WARNING: Cannot park between bed expansion scans because "
                    "no park_macro is configured in [bed_expansion].",
                ],
            )

    def test_rejected_mesh_limit_fails_run(self):
        with tempfile.TemporaryDirectory() as output_dir:
            plugin = self.make_plugin(output_dir)
            plugin.max_rejected_meshes_before_fail = 2
            plugin.consecutive_rejected_meshes = 1
            candidate = FakeZMesh([[.2, 0.], [0., 0.]])
            bed_mesh = SimpleNamespace(
                get_mesh=lambda: candidate,
                set_mesh=lambda mesh: None,
            )
            plugin.printer = SimpleNamespace(
                lookup_object=lambda name, default=None: (
                    bed_mesh if name == "bed_mesh" else default
                ))

            accepted = plugin._capture_mesh(20.)

            self.assertFalse(accepted)
            self.assertFalse(plugin.active)
            self.assertEqual(plugin.phase, "failed")
            self.assertIn("2 consecutive", plugin.last_error)

    def test_accepted_mesh_resets_rejected_mesh_count(self):
        with tempfile.TemporaryDirectory() as output_dir:
            plugin = self.make_plugin(output_dir)
            plugin.consecutive_rejected_meshes = 2
            plugin.printer = SimpleNamespace(
                lookup_object=lambda name, default=None: (
                    SimpleNamespace(
                        get_mesh=lambda: FakeZMesh([[.005, 0.], [0., 0.]]))
                    if name == "bed_mesh" else default
                ))

            plugin._capture_mesh(20.)

            self.assertEqual(plugin.consecutive_rejected_meshes, 0)
            self.assertFalse(plugin.last_mesh_rejected)

    def test_failure_elapsed_time_uses_current_monotonic_time(self):
        with tempfile.TemporaryDirectory() as output_dir:
            plugin = self.make_plugin(output_dir)
            plugin.run_file = os.path.join(output_dir, "run.jsonl")
            plugin.reactor.current_time = 310.
            plugin.analysis_started_at = 100.

            plugin._finish_run(25., "failed", "mesh failure")

            with open(plugin.run_file) as result_file:
                records = [json.loads(line) for line in result_file]
            self.assertEqual(records[-1]["elapsed_s"], 210.)

    def test_abort_finishes_active_run_and_turns_off_heater(self):
        with tempfile.TemporaryDirectory() as output_dir:
            plugin = self.make_plugin(output_dir)
            plugin.run.update({
                "keep_heater_on": True,
                "save_profile": True,
            })
            plugin.run_file = os.path.join(output_dir, "abort.jsonl")
            plugin.reactor.current_time = 50.
            plugin.analysis_started_at = 10.

            plugin._abort_active("Print cancelled")

            self.assertFalse(plugin.active)
            self.assertEqual(plugin.phase, "interrupted")
            self.assertEqual(plugin.last_error, "Print cancelled")
            self.assertIn("M140 S0.000", plugin.gcode.scripts)
            with open(plugin.run_file) as result_file:
                records = [json.loads(line) for line in result_file]
            self.assertEqual(records[-1]["result"], "interrupted")

    def test_command_error_aborts_active_run(self):
        with tempfile.TemporaryDirectory() as output_dir:
            plugin = self.make_plugin(output_dir)
            plugin.run_file = os.path.join(output_dir, "error.jsonl")

            plugin._handle_command_error()

            self.assertFalse(plugin.active)
            self.assertIn("G-code command error", plugin.last_error)

    def test_render_completed_run_displays_console_image(self):
        with tempfile.TemporaryDirectory() as output_dir:
            plugin = self.make_plugin(output_dir)
            plugin.run_file = os.path.join(output_dir, "run.jsonl")
            plugin.render_mode = "baseline"
            plugin.render_view = "surface"
            plugin.printer_data_dir = "/home/uboe/printer_data"
            output_file = (
                "/home/uboe/printer_data/logs/bed_expansion/run.gif")
            callbacks = []
            plugin.reactor.register_async_callback = (
                lambda callback: callbacks.append(callback))

            with mock.patch.object(
                plugin, "_render_run_file", return_value=output_file
            ):
                class ImmediateThread:
                    def __init__(self, target, args, **kwargs):
                        self.target = target
                        self.args = args

                    def start(self):
                        self.target(*self.args)

                with mock.patch.object(
                    bed_expansion.threading, "Thread", ImmediateThread
                ):
                    plugin._render_finished_run()

            self.assertIn("background", plugin.gcode.messages[-1])
            callbacks[0](0.)
            self.assertEqual(len(plugin.gcode.raw_messages), 1)
            message = plugin.gcode.raw_messages[0]
            self.assertIn(
                "../server/files/logs/bed_expansion/run.gif", message)
            self.assertIn("<img", message)

    def test_wait_profile_persistence_can_be_enabled(self):
        with tempfile.TemporaryDirectory() as output_dir:
            plugin = self.make_plugin(output_dir)
            plugin.run.update({"save_profile": True})
            plugin.mesh_reject_tolerance = .1
            plugin.save_wait_profile = True
            plugin.sample_elapsed_times = [10., 20.]
            plugin.stable_count = 2
            plugin.reactor.current_time = 30.

            plugin._finish_run(30., "stable")

            self.assertIn("85", plugin.heatsoak_profiles)
            self.assertEqual(
                plugin.heatsoak_profiles["85"]["heatsoak_time_s"], 20.)

    def test_printer_data_root_matches_config_file_parent(self):
        self.assertEqual(
            bed_expansion.BedExpansion._printer_data_dir({
                "config_file": "/home/user/printer_data/config/printer.cfg",
            }),
            "/home/user/printer_data",
        )

    def test_preparation_uses_synchronous_klipper_commands(self):
        with tempfile.TemporaryDirectory() as output_dir:
            plugin = self.make_plugin(output_dir)
            plugin.active = True
            plugin.phase = "home"
            toolhead = SimpleNamespace(
                get_status=lambda eventtime: {"homed_axes": ""})
            bed_mesh = SimpleNamespace(
                bmc=SimpleNamespace(probe_mgr=SimpleNamespace(
                    probe_helper=SimpleNamespace(speed=100.))),
                get_mesh=lambda: FakeZMesh([[0., 0.], [0., 0.]]))
            heater = SimpleNamespace(get_temp=lambda eventtime: (85., 85.))
            heaters = SimpleNamespace(lookup_heater=lambda name: heater)
            plugin.printer = SimpleNamespace(
                lookup_object=lambda name, default=None: (
                    toolhead if name == "toolhead"
                    else bed_mesh if name == "bed_mesh"
                    else heaters if name == "heaters"
                    else default
                ))
            plugin.run.update({
                "mesh_command": "BED_MESH_CALIBRATE",
                "speed": None,
                "probe_count": None,
                "mesh_min": None,
                "mesh_max": None,
            })
            plugin._find_leveler = lambda: (
                SimpleNamespace(), "QUAD_GANTRY_LEVEL")
            plugin._bed_heater = lambda: heater
            plugin.previous_mesh = None
            plugin.stable_count = 0

            wake_time = plugin._timer_step(1.)

            self.assertEqual(wake_time, 120.)
            self.assertEqual(plugin.phase, "interval")
            self.assertEqual(plugin.gcode.scripts[:5], [
                "G28 X Y Z",
                "QUAD_GANTRY_LEVEL",
                "M140 S85.000",
                "TEMPERATURE_WAIT SENSOR=heater_bed MINIMUM=85.000",
                "BED_MESH_CALIBRATE "
                "PROFILE=__bed_expansion_analysis__",
            ])

    def test_wait_timeout_action_error_finishes_failed_and_heater_off(self):
        with tempfile.TemporaryDirectory() as output_dir:
            plugin = self.make_plugin(output_dir)
            plugin.active = True
            plugin.run.update({
                "keep_heater_on": True,
                "save_profile": False,
            })
            plugin.run_file = os.path.join(output_dir, "wait.jsonl")
            plugin.reactor.current_time = 610.
            plugin.analysis_started_at = 10.

            plugin._finish_run(610., "failed", "Bed did not stabilize")

            self.assertIn("M140 S0.000", plugin.gcode.scripts)
            with open(plugin.run_file) as result_file:
                records = [json.loads(line) for line in result_file]
            self.assertEqual(records[-1]["result"], "failed")

    def test_wait_reports_stability_and_timeout_correctly_at_deadline(self):
        for stable, timeout_action in ((True, "error"), (False, "warn"),
                                       (False, "error")):
            with self.subTest(stable=stable, action=timeout_action), \
                    tempfile.TemporaryDirectory() as output_dir:
                plugin = self.make_plugin(output_dir)
                plugin.run.update({
                    "mode": "wait", "keep_heater_on": True,
                    "save_profile": False,
                })
                plugin.save_wait_profile = False
                plugin.default_interval = 120.
                plugin.default_timeout = 600.
                plugin.default_tolerance = .01
                plugin.default_metric = "max_abs"
                plugin.default_stable_window = 2
                plugin.reactor.current_time = 610.
                mesh = FakeZMesh([[.005 if stable else .02, 0.], [0., 0.]])
                plugin.printer = SimpleNamespace(
                    is_shutdown=lambda: False,
                    lookup_object=lambda name: SimpleNamespace(
                        get_mesh=lambda: mesh))
                plugin._mesh_parameters = lambda gcmd: {}
                plugin._initialize_run = lambda gcmd, mode, params: 10.
                plugin._prepare_synchronous_run = lambda eventtime: None
                plugin._start_mesh_scan = (
                    lambda eventtime: plugin._capture_mesh(eventtime))
                command = WaitCommand(TARGET=85, ON_TIMEOUT=timeout_action)

                if not stable and timeout_action == "error":
                    with self.assertRaisesRegex(ValueError, "did not stabilize"):
                        plugin.cmd_BED_EXPANSION_WAIT(command)
                else:
                    plugin.cmd_BED_EXPANSION_WAIT(command)

                with open(plugin.run_file) as result_file:
                    records = [json.loads(line) for line in result_file]
                result = "stable" if stable else (
                    "timeout" if timeout_action == "warn" else "failed")
                self.assertEqual(records[-1]["result"], result)
                if stable:
                    self.assertEqual(len(plugin.gcode.raw_messages), 1)
                    recap = plugin.gcode.raw_messages[0]
                    self.assertIn("#a3e635", recap)
                    self.assertIn("600.0 seconds at 85.0 C", recap)
                    self.assertIn("stable comparisons: 2/2", recap)
                    self.assertIn("max_abs: 0.005000 mm", recap)
                    self.assertIn(plugin.run_file, recap)
                else:
                    self.assertEqual(plugin.gcode.raw_messages, [])
                    if timeout_action == "warn":
                        self.assertTrue(any(
                            "timeout" in msg for msg in command.messages))

    def test_mesh_parameters_override_defaults(self):
        plugin = self.make_plugin(".")
        plugin.mesh_command = "BED_MESH_CALIBRATE"
        plugin.default_mesh_speed = 75.
        plugin.default_probe_count = (20, 20)
        plugin.default_mesh_min = (10., 10.)
        plugin.default_mesh_max = (200., 200.)

        parameters = plugin._mesh_parameters(MeshCommand(
            SPEED="40",
            PROBE_COUNT="8,10",
            MESH_MIN="20,25",
            MESH_MAX="180,190",
            MESH_COMMAND="MY_BED_MESH",
            PROFILE="ratos",
        ))

        self.assertEqual(parameters, {
            "mesh_command": "MY_BED_MESH",
            "mesh_profile": "ratos",
            "speed": 40.,
            "probe_count": (8, 10),
            "mesh_min": (20., 25.),
            "mesh_max": (180., 190.),
        })

    def test_mesh_scan_uses_overrides_without_retaining_speed(self):
        with tempfile.TemporaryDirectory() as output_dir:
            plugin = self.make_plugin(output_dir)
            plugin.run.update({
                "mesh_command": "BED_MESH_CALIBRATE METHOD=rapid",
                "speed": 60.,
                "probe_count": (10, 12),
                "mesh_min": (20., 25.),
                "mesh_max": (500., 550.),
                "mesh_profile": "ratos",
            })
            observed_speeds = []

            class ProbeManager:
                def __init__(self):
                    self.probe_helper = SimpleNamespace(speed=100.)

            probe_manager = ProbeManager()
            bed_mesh = SimpleNamespace(
                bmc=SimpleNamespace(probe_mgr=probe_manager),
                get_mesh=lambda: FakeZMesh([[0., 0.], [0., 0.]]))
            plugin.printer = SimpleNamespace(
                lookup_object=lambda name: bed_mesh)
            plugin.gcode.run_script_from_command = (
                lambda script: (
                    observed_speeds.append(
                        (script, probe_manager.probe_helper.speed)),
                    setattr(plugin.reactor, "current_time", 55.),
                ))

            plugin._start_mesh_scan(10.)

            self.assertEqual(probe_manager.probe_helper.speed, 100.)
            self.assertEqual(observed_speeds, [(
                "BED_MESH_CALIBRATE METHOD=rapid "
                "SCAN_SPEED=60.0 PROBE_COUNT=10,12 "
                "MESH_MIN=20.0,25.0 MESH_MAX=500.0,550.0 "
                "PROFILE=ratos",
                60.,
            )])
            self.assertEqual(plugin.next_scan_at, 175.)

    def test_mesh_scan_without_overrides_uses_configured_command_only(self):
        with tempfile.TemporaryDirectory() as output_dir:
            plugin = self.make_plugin(output_dir)
            plugin.run.update({
                "mesh_command": "BED_MESH_CALIBRATE",
                "speed": None,
                "probe_count": None,
                "mesh_min": None,
                "mesh_max": None,
            })
            bed_mesh = SimpleNamespace(
                bmc=SimpleNamespace(probe_mgr=SimpleNamespace(
                    probe_helper=SimpleNamespace(speed=100.))),
                get_mesh=lambda: FakeZMesh([[0., 0.], [0., 0.]]))
            plugin.printer = SimpleNamespace(
                lookup_object=lambda name: bed_mesh)

            plugin._start_mesh_scan(10.)

            self.assertEqual(
                plugin.gcode.scripts[:1],
                ["BED_MESH_CALIBRATE PROFILE=__bed_expansion_analysis__"],
            )

    def test_mesh_scan_rehomes_z_immediately_before_scanning(self):
        with tempfile.TemporaryDirectory() as output_dir:
            plugin = self.make_plugin(output_dir)
            plugin.run.update({
                "mesh_command": "BED_MESH_CALIBRATE",
                "speed": None,
                "probe_count": None,
                "mesh_min": None,
                "mesh_max": None,
            })
            plugin.rehome_z_before_scan = True
            plugin.measure_home_drift = False
            plugin.reactor.current_time = 10.
            bed_mesh = SimpleNamespace(
                bmc=SimpleNamespace(probe_mgr=SimpleNamespace(
                    probe_helper=SimpleNamespace(speed=100.))),
                get_mesh=lambda: FakeZMesh([[0., 0.], [0., 0.]]))
            plugin.printer = SimpleNamespace(
                lookup_object=lambda name: bed_mesh)

            plugin._start_mesh_scan(10.)

            self.assertEqual(
                plugin.gcode.scripts[:3],
                [
                    "BED_MESH_CLEAR",
                    "G28 Z",
                    "BED_MESH_CALIBRATE "
                    "PROFILE=__bed_expansion_analysis__",
                ],
            )
            self.assertEqual(plugin.phase, "stable")
            self.assertEqual(plugin.active, False)

    def test_mesh_scan_relevels_before_rehoming_and_scanning(self):
        with tempfile.TemporaryDirectory() as output_dir:
            plugin = self.make_plugin(output_dir)
            plugin.run.update({
                "mesh_command": "BED_MESH_CALIBRATE",
                "speed": None,
                "probe_count": None,
                "mesh_min": None,
                "mesh_max": None,
            })
            plugin.relevel_before_scan = True
            plugin.rehome_z_before_scan = True
            plugin.measure_home_drift = False
            plugin._find_leveler = lambda: (
                SimpleNamespace(), "QUAD_GANTRY_LEVEL")
            bed_mesh = SimpleNamespace(
                bmc=SimpleNamespace(probe_mgr=SimpleNamespace(
                    probe_helper=SimpleNamespace(speed=100.))),
                get_mesh=lambda: FakeZMesh([[0., 0.], [0., 0.]]))
            plugin.printer = SimpleNamespace(
                lookup_object=lambda name: bed_mesh)

            plugin._start_mesh_scan(10.)

            self.assertEqual(plugin.gcode.scripts[:4], [
                "BED_MESH_CLEAR",
                "QUAD_GANTRY_LEVEL",
                "G28 Z",
                "BED_MESH_CALIBRATE "
                "PROFILE=__bed_expansion_analysis__",
            ])

    def test_qgl_macro_override_is_used(self):
        with tempfile.TemporaryDirectory() as output_dir:
            plugin = self.make_plugin(output_dir)
            plugin.qgl_macro = (
                "_QUAD_GANTRY_LEVEL horizontal_move_z=1 "
                "retry_tolerance=0.04")
            plugin.printer = SimpleNamespace(
                lookup_object=lambda name, default=None: (
                    SimpleNamespace()
                    if name == "quad_gantry_level" else default))

            _, command = plugin._find_leveler()

            self.assertEqual(
                command,
                "_QUAD_GANTRY_LEVEL horizontal_move_z=1 "
                "retry_tolerance=0.04",
            )

    def test_home_drift_uses_fixed_reference_probe(self):
        with tempfile.TemporaryDirectory() as output_dir:
            plugin = self.make_plugin(output_dir)
            readings = iter([0.1, 0.125])
            probe = SimpleNamespace(
                get_offsets=lambda: (14., -7., -1.),
                get_status=lambda eventtime: {
                    "last_z_result": next(readings),
                },
            )
            bed_mesh = SimpleNamespace(
                bmc=SimpleNamespace(
                    probe_mgr=SimpleNamespace(
                        get_zero_ref_pos=lambda: (296., 300.675))))
            plugin.printer = SimpleNamespace(
                lookup_object=lambda name, default=None: (
                    probe if name == "probe"
                    else bed_mesh if name == "bed_mesh"
                    else default))

            self.assertEqual(plugin._measure_home_drift(), 0.)
            self.assertAlmostEqual(
                plugin._measure_home_drift(), .025)
            self.assertEqual(
                plugin.gcode.scripts,
                [
                    "G0 X282.000000 Y307.675000",
                    "PROBE SAMPLES=1 SAMPLES_TOLERANCE_RETRIES=0",
                    "G0 X282.000000 Y307.675000",
                    "PROBE SAMPLES=1 SAMPLES_TOLERANCE_RETRIES=0",
                ],
            )
            self.assertAlmostEqual(
                plugin.cumulative_home_drift_mm, .025)

    def test_load_restores_saved_sample_and_optional_profile(self):
        with tempfile.TemporaryDirectory() as output_dir:
            filename = "saved_run.jsonl"
            sample = {
                "type": "sample",
                "sample_index": 3,
                "probed_matrix": [[.1, .2], [.3, .4]],
                "mesh_params": {
                    "min_x": 10.,
                    "max_x": 20.,
                    "min_y": 10.,
                    "max_y": 20.,
                    "x_count": 2,
                    "y_count": 2,
                    "mesh_x_pps": 0,
                    "mesh_y_pps": 0,
                    "algo": "direct",
                    "tension": .2,
                },
            }
            with open(os.path.join(output_dir, filename), "w") as output:
                output.write(json.dumps(sample) + "\n")

            class FakeBedMesh:
                def __init__(self):
                    self.mesh = None
                    self.profiles = []

                def set_mesh(self, mesh):
                    self.mesh = mesh

                def save_profile(self, name):
                    self.profiles.append(name)

            class FakeBedMeshError(Exception):
                pass

            bed_mesh = FakeBedMesh()
            plugin = bed_expansion.BedExpansion.__new__(
                bed_expansion.BedExpansion)
            plugin.output_dir = output_dir
            plugin.printer = SimpleNamespace(
                lookup_object=lambda name: bed_mesh)
            command = LoadCommand(
                RUN=filename, SAMPLE="3", PROFILE="heatsoak_85c")
            fake_module = SimpleNamespace(
                ZMesh=FakeZMesh, BedMeshError=FakeBedMeshError)

            with mock.patch.object(
                bed_expansion.importlib,
                "import_module",
                return_value=fake_module,
            ):
                plugin.cmd_BED_EXPANSION_LOAD(command)

            self.assertEqual(
                bed_mesh.mesh.get_probed_matrix(),
                [[.1, .2], [.3, .4]],
            )
            self.assertEqual(bed_mesh.profiles, ["heatsoak_85c"])


if __name__ == "__main__":
    unittest.main()
