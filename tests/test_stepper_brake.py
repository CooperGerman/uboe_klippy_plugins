import unittest
from unittest import mock

from stepper_brake import StepperBrake


class StepperBrakeEnableTests(unittest.TestCase):
    def setUp(self):
        self.brake = StepperBrake.__new__(StepperBrake)
        self.brake._pin_obj = mock.Mock()
        self.brake.release_on_move = True
        self.brake.engage_on_motor_off = True
        self.brake.brake_configs = [
            {'stepper': mock.Mock(_brake_engaged=False),
             'name': 'stepper_x'},
            {'stepper': mock.Mock(_brake_engaged=False),
             'name': 'stepper_z'},
        ]

    def test_motor_enable_reasserts_release_even_when_flags_match(self):
        self.brake._on_stepper_enable_change(12.5, True)

        self.brake._pin_obj.set_digital.assert_called_once_with(12.5, 0)
        self.assertTrue(all(
            not cfg['stepper']._brake_engaged
            for cfg in self.brake.brake_configs
        ))

    def test_motor_disable_reasserts_engage_even_when_flags_match(self):
        for cfg in self.brake.brake_configs:
            cfg['stepper']._brake_engaged = True

        self.brake._on_stepper_enable_change(24.0, False)

        self.brake._pin_obj.set_digital.assert_called_once_with(24.0, 1)
        self.assertTrue(all(
            cfg['stepper']._brake_engaged
            for cfg in self.brake.brake_configs
        ))

    def test_disabled_automatic_action_does_not_change_brake(self):
        self.brake.release_on_move = False
        self.brake.engage_on_motor_off = False

        self.brake._on_stepper_enable_change(1.0, True)
        self.brake._on_stepper_enable_change(2.0, False)

        self.brake._pin_obj.set_digital.assert_not_called()


if __name__ == "__main__":
    unittest.main()
