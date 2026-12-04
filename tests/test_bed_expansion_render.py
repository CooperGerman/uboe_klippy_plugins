import json
import os
import tempfile
import unittest

import bed_expansion_render


class BedExpansionRenderTests(unittest.TestCase):
    def samples(self):
        return [
            {
                "type": "sample",
                "sample_index": 0,
                "elapsed_s": 0.,
                "probed_matrix": [[0., .1], [.2, .3]],
                "mesh_matrix": [[0., .05, .1], [.1, .15, .2],
                                [.2, .25, .3]],
                "delta_from_previous": None,
                "metrics": None,
                "cumulative_home_drift_mm": 0.,
                "mesh_params": {
                    "min_x": 10., "max_x": 20.,
                    "min_y": 10., "max_y": 20.,
                },
            },
            {
                "type": "sample",
                "sample_index": 1,
                "elapsed_s": 120.,
                "probed_matrix": [[.02, .08], [.25, .28]],
                "mesh_matrix": [[.02, .04, .08], [.135, .16, .17],
                                [.25, .265, .28]],
                "delta_from_previous": [[.02, -.02], [.05, -.02]],
                "metrics": {"max_abs_delta_mm": .05},
                "cumulative_home_drift_mm": .04,
                "mesh_params": {
                    "min_x": 10., "max_x": 20.,
                    "min_y": 10., "max_y": 20.,
                },
            },
        ]

    def test_load_samples_rejects_too_few_meshes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "run.jsonl")
            with open(path, "w") as output:
                output.write(json.dumps({"type": "run"}) + "\n")
            with self.assertRaisesRegex(ValueError, "two bed-mesh"):
                bed_expansion_render.load_samples(path)

    def test_prepare_frames_supports_each_mode(self):
        samples = self.samples()
        baseline = bed_expansion_render.prepare_frames(
            samples, "baseline", apply_home_drift=False)
        previous = bed_expansion_render.prepare_frames(
            samples, "previous", apply_home_drift=False)
        absolute = bed_expansion_render.prepare_frames(
            samples, "absolute", apply_home_drift=False)

        self.assertAlmostEqual(float(baseline[1, 0, 0]), .02)
        self.assertAlmostEqual(float(previous[1, 1, 0]), .035)
        self.assertAlmostEqual(float(absolute[0, 1, 1]), .15)
        self.assertAlmostEqual(float(previous[0, 0, 0]), 0.)

    def test_prepare_frames_defaults_to_interpolated_mesh(self):
        frames = bed_expansion_render.prepare_frames(
            self.samples(), "absolute")
        self.assertEqual(frames.shape, (2, 3, 3))
        self.assertAlmostEqual(float(frames[0, 1, 1]), .15)
        self.assertAlmostEqual(float(frames[1, 0, 0]), .06)

    def test_prepare_frames_can_disable_home_drift(self):
        frames = bed_expansion_render.prepare_frames(
            self.samples(), "absolute",
            apply_home_drift=False)
        self.assertAlmostEqual(float(frames[1, 0, 0]), .02)

    def test_prepare_frames_supports_raw_probed_data(self):
        frames = bed_expansion_render.prepare_frames(
            self.samples(), "previous", "probed")
        self.assertEqual(frames.shape, (2, 2, 2))
        self.assertAlmostEqual(float(frames[1, 1, 0]), .05)

    def test_render_writes_nonempty_gif(self):
        with tempfile.TemporaryDirectory() as directory:
            output = os.path.join(directory, "run.gif")
            rendered = bed_expansion_render.render_gif(
                self.samples(), output, mode="baseline", fps=2., dpi=40)
            self.assertEqual(rendered, output)
            with open(output, "rb") as result:
                self.assertEqual(result.read(6), b"GIF89a")
            self.assertGreater(os.path.getsize(output), 1000)

    def test_render_surface_writes_nonempty_gif(self):
        with tempfile.TemporaryDirectory() as directory:
            output = os.path.join(directory, "run_surface.gif")
            rendered = bed_expansion_render.render_gif(
                self.samples(), output, mode="baseline", view="surface",
                fps=2., dpi=40, z_exaggeration=3.)
            self.assertEqual(rendered, output)
            with open(output, "rb") as result:
                self.assertEqual(result.read(6), b"GIF89a")
            self.assertGreater(os.path.getsize(output), 1000)

    def test_render_timeline_handles_multiple_samples(self):
        with tempfile.TemporaryDirectory() as directory:
            output = os.path.join(directory, "run_timeline.gif")
            rendered = bed_expansion_render.render_gif(
                self.samples(), output, mode="previous",
                fps=2., dpi=40)
            self.assertTrue(os.path.isfile(rendered))
            self.assertGreater(os.path.getsize(output), 1000)

    def test_render_rejects_nonpositive_z_exaggeration(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, "z_exaggeration"):
                bed_expansion_render.render_gif(
                    self.samples(),
                    os.path.join(directory, "run.gif"),
                    view="surface",
                    z_exaggeration=0.,
                )


if __name__ == "__main__":
    unittest.main()
