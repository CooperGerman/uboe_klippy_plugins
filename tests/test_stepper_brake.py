import unittest
from unittest import mock

from stepper_brake import StepperBrake


class StepperBrakeEnableTests(unittest.TestCase):
    def setUp(self):
        self.brake = StepperBrake.__new__(StepperBrake)
        self.brake._pin_obj = mock.Mock()
        self.brake._last_brake_command = None
        self.brake.release_on_move = True
        self.brake.engage_on_motor_off = True
        self.brake.brake_configs = [
            {'stepper': mock.Mock(_brake_engaged=False),
             'name': 'stepper_x',
             'movement_callback': mock.sentinel.x_callback},
            {'stepper': mock.Mock(_brake_engaged=False),
             'name': 'stepper_z',
             'movement_callback': mock.sentinel.z_callback},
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

    def test_same_time_stepper_events_send_one_brake_command(self):
        self.brake._on_stepper_enable_change(12.5, True)
        self.brake._on_stepper_enable_change(12.5, True)

        self.brake._pin_obj.set_digital.assert_called_once_with(12.5, 0)

    def test_later_motor_enable_reasserts_release_again(self):
        self.brake._on_stepper_enable_change(12.5, True)
        self.brake._on_stepper_enable_change(13.5, True)

        self.assertEqual(
            self.brake._pin_obj.set_digital.call_args_list,
            [mock.call(12.5, 0), mock.call(13.5, 0)],
        )

    def test_movement_releases_manually_engaged_brake_when_enabled(self):
        stepper = self.brake.brake_configs[0]['stepper']
        stepper._brake_engaged = True

        self.brake._on_stepper_movement(stepper, 18.0)

        self.brake._pin_obj.set_digital.assert_called_once_with(18.0, 0)
        stepper.add_active_callback.assert_called_once_with(
            mock.sentinel.x_callback
        )
        self.assertTrue(all(
            not cfg['stepper']._brake_engaged
            for cfg in self.brake.brake_configs
        ))

    def test_movement_rearms_callback_without_rewriting_released_brake(self):
        stepper = self.brake.brake_configs[1]['stepper']

        self.brake._on_stepper_movement(stepper, 18.0)

        self.brake._pin_obj.set_digital.assert_not_called()
        stepper.add_active_callback.assert_called_once_with(
            mock.sentinel.z_callback
        )

    def test_disabled_automatic_action_does_not_change_brake(self):
        self.brake.release_on_move = False
        self.brake.engage_on_motor_off = False

        self.brake._on_stepper_enable_change(1.0, True)
        self.brake._on_stepper_enable_change(2.0, False)

        self.brake._pin_obj.set_digital.assert_not_called()


if __name__ == "__main__":
    unittest.main()
