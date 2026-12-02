from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from wareApp import tasks
from wareApp.mqtt import load


class LoadHandlerTests(SimpleTestCase):
    def setUp(self):
        # No AlarmSetting rows: the site fields decide (no database here).
        no_setting = patch("wareApp.mqtt.services.alarm_policy.setting", return_value=None)
        no_setting.start()
        self.addCleanup(no_setting.stop)

    message = (
        "Load_Power:14,R_Volt:230,Y_Volt:231,B_Volt:232,R_Current:1,Y_Current:2,"
        "B_Current:3,Power_Source:1,Status:ON,Meter_Number:2,Time:now"
    )

    def test_parser_reads_gateway_payload(self):
        values = load._parse_load_message(self.message)

        self.assertEqual(values["load_power"], 14.0)
        self.assertEqual(values["power_source"], "1")
        self.assertEqual(values["meter_number"], 2)

    def test_parser_accepts_gateway_fields_in_any_order(self):
        values = load._parse_load_message(",".join(reversed(self.message.split(","))))

        self.assertEqual(values["load_power"], 14.0)
        self.assertEqual(values["status"], "ON")

    def test_parser_reads_plain_power_factor_payload(self):
        values = load._parse_load_message(
            f"{self.message},R_Power_Factor:0.8,"
            "Y_Power_Factor:0.9,B_Power_Factor:1.0"
        )

        self.assertEqual(values["power_factors"], (0.8, 0.9, 1.0))

    def test_creates_first_load_power_record(self):
        site = SimpleNamespace(id=156, show_voltage_alarms=False, is_pf_visible=False)
        entries = Mock(exists=Mock(return_value=False))
        with patch(
            "wareApp.mqtt.load.SiteLoadPower.objects.filter", return_value=entries
        ), patch("wareApp.mqtt.load.SiteLoadPower.objects.create") as create:
            load.handle_load_message(site, 156, "gateway-01", self.message)

        self.assertEqual(create.call_args.kwargs["min_load"], 14.0)
        self.assertEqual(create.call_args.kwargs["Supply_Source"], "1")

    def test_updates_existing_load_power_record(self):
        site = SimpleNamespace(id=156, show_voltage_alarms=False, is_pf_visible=False)
        entries = Mock(exists=Mock(return_value=True))
        with patch(
            "wareApp.mqtt.load.SiteLoadPower.objects.filter", return_value=entries
        ):
            load.handle_load_message(site, 156, "gateway-01", self.message)

        self.assertEqual(entries.update.call_args.kwargs["Site_Total_Load"], 14.0)
        self.assertEqual(entries.update.call_args.kwargs["Status"], "ON")

    def test_does_not_evaluate_power_factor_for_first_load_record(self):
        site = SimpleNamespace(id=156, show_voltage_alarms=False, is_pf_visible=True)
        entries = Mock(exists=Mock(return_value=False))
        with patch(
            "wareApp.mqtt.load.SiteLoadPower.objects.filter", return_value=entries
        ), patch("wareApp.mqtt.load.SiteLoadPower.objects.create"), patch(
            "wareApp.mqtt.load._record_power_factor_alarm"
        ) as record_pf:
            load.handle_load_message(site, 156, "gateway-01", self.message)

        record_pf.assert_not_called()

    def test_power_factor_record_uses_zero_for_non_violating_phases(self):
        site = SimpleNamespace(
            id=156,
            is_pf_visible=True,
            r_phase_pf_threshold=0.9,
            y_phase_pf_threshold=0.9,
            b_phase_pf_threshold=0.9,
        )
        values = {
            "power_factors": (0.8, 0.95, 0.95),
            "status": "ON",
            "power_source": "1",
            "meter_number": 2,
        }
        with patch("wareApp.mqtt.load.PowerFactorData.objects.create") as create, patch(
            "wareApp.mqtt.load.raise_power_alarm"
        ) as raise_alarm:
            load._record_power_factor_alarm(site, values)

        self.assertEqual(raise_alarm.call_args.args[1], 2)  # Low Power Factor
        self.assertEqual(raise_alarm.call_args.kwargs["repeat_every"], load.ALARM_REPEAT)

        self.assertEqual(create.call_args.kwargs["r_phase_pf"], 0.8)
        self.assertEqual(create.call_args.kwargs["y_phase_pf"], 0.0)
        self.assertEqual(create.call_args.kwargs["b_phase_pf"], 0.0)

    VOLT_SITE = dict(
        id=156,
        show_voltage_alarms=True,
        r_phase_voltage_threshold_max=220,
        y_phase_voltage_threshold_max=220,
        b_phase_voltage_threshold_max=220,
        r_phase_voltage_threshold_min=180,
        y_phase_voltage_threshold_min=180,
        b_phase_voltage_threshold_min=180,
    )

    def run_voltage(self, site, readings, parameter_type):
        """Feeds readings (r=y=b volts) through _record_voltage_alarm; returns (rows saved, alarms)."""
        from django.core.cache import cache

        cache.clear()
        with patch("wareApp.mqtt.load.SiteLoadParameters.objects.create") as create, \
                patch("wareApp.mqtt.load.raise_power_alarm") as raise_alarm:
            for volts in readings:
                values = {"r_volt": volts, "y_volt": volts, "b_volt": volts, "power_source": "1", "meter_number": 2}
                load._record_voltage_alarm(site, values, parameter_type,
                                           load._voltage_thresholds(site, parameter_type))
        return create.call_count, raise_alarm

    def test_high_voltage_alarm_requires_sustained_readings_and_notifies(self):
        site = SimpleNamespace(**self.VOLT_SITE)
        saved, raise_alarm = self.run_voltage(site, [230.0] * 4, 0)
        self.assertEqual(saved, 4)
        raise_alarm.assert_not_called()                     # 4 in a row: not yet
        saved, raise_alarm = self.run_voltage(site, [230.0] * 5, 0)
        raise_alarm.assert_called_once()                    # 5 in a row
        args, kwargs = raise_alarm.call_args
        self.assertEqual(args, (site, 0))  # High Voltage
        self.assertEqual(kwargs["power_source"], "1")
        self.assertEqual(kwargs["priority"], 0)
        self.assertEqual(kwargs["repeat_every"], load.ALARM_REPEAT)
        self.assertEqual(kwargs["values"], {"r_phase": 230.0, "y_phase": 230.0, "b_phase": 230.0})
        send, data = kwargs["email"]
        self.assertIs(send, load.send_alarm_for_high_voltage)
        self.assertEqual(
            data,
            {
                "r_volts": 230.0,
                "y_volts": 230.0,
                "b_volts": 230.0,
                "r_volt_threshold": 220,
                "y_volt_threshold": 220,
                "b_volt_threshold": 220,
                "site_id": 156,
            },
        )

    def test_low_voltage_alarm_needs_five_low_readings_in_a_row(self):
        site = SimpleNamespace(**self.VOLT_SITE)
        # 4 low, one normal (starts again), 4 low: no alarm; normal readings are not saved.
        saved, raise_alarm = self.run_voltage(site, [170.0] * 4 + [200.0] + [170.0] * 4, 1)
        self.assertEqual(saved, 8)
        raise_alarm.assert_not_called()
        saved, raise_alarm = self.run_voltage(site, [200.0] * 3 + [170.0] * 5, 1)
        self.assertEqual(saved, 5)
        raise_alarm.assert_called_once()

    def test_source_with_spaces_gives_a_safe_cache_key(self):
        import warnings
        site = SimpleNamespace(**self.VOLT_SITE)
        from django.core.cache import cache
        cache.clear()
        with warnings.catch_warnings(record=True) as caught, \
                patch("wareApp.mqtt.load.SiteLoadParameters.objects.create"), \
                patch("wareApp.mqtt.load.raise_power_alarm"):
            warnings.simplefilter("always")
            load._record_voltage_alarm(site, {"r_volt": 230.0, "y_volt": 230.0, "b_volt": 230.0,
                                              "power_source": "Mains Supply", "meter_number": 1}, 0,
                                       load._voltage_thresholds(site, 0))
        self.assertFalse([w for w in caught if "CacheKeyWarning" in type(w.message).__name__])

    def test_normal_voltage_is_not_saved(self):
        site = SimpleNamespace(**self.VOLT_SITE)
        saved, raise_alarm = self.run_voltage(site, [200.0] * 20, 0)
        self.assertEqual(saved, 0)
        saved, raise_alarm = self.run_voltage(site, [200.0] * 20, 1)
        self.assertEqual(saved, 0)

    def test_power_factor_size_counts_and_check_without_pf_table(self):
        site = SimpleNamespace(id=111, is_pf_visible=False, r_phase_pf_threshold=0.9,
                               y_phase_pf_threshold=0.9, b_phase_pf_threshold=0.9)
        base = {"status": "ON", "power_source": "MAINS", "meter_number": 1}
        with patch("wareApp.mqtt.load.PowerFactorData.objects.create") as create, \
                patch("wareApp.mqtt.load.raise_power_alarm") as raise_alarm:
            load._record_power_factor_alarm(site, {**base, "power_factors": (0.98, -0.97, 0.97)})   # export meter
            raise_alarm.assert_not_called()
            load._record_power_factor_alarm(site, {**base, "power_factors": (0.96, 0.92, -0.85)})
        raise_alarm.assert_called_once()
        self.assertEqual(create.call_args.kwargs["b_phase_pf"], -0.85)
        self.assertEqual(raise_alarm.call_args.kwargs["severity"], 0.85)
        # No limits set and the PF table off: not checked.
        self.assertIsNone(load._pf_thresholds(SimpleNamespace(id=5, is_pf_visible=False), {}))

    def test_processing_task_resolves_site_and_calls_handler(self):
        site = SimpleNamespace(id=156)
        with patch("wareApp.tasks.site_config.site", return_value=site), patch(
            "wareApp.mqtt.handlers.handle_load_message"
        ) as handle:
            tasks.process_load_message.run(156, "gateway-01", self.message)

        handle.assert_called_once_with(site, 156, "gateway-01", self.message)
