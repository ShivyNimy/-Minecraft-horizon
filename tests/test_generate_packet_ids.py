import contextlib
import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock

from tools import generate_packet_ids

VERSION = {"protocol_version": 777, "name": "26.3"}

# The data generator's report, in the shape `--reports` writes it: every state and
# direction is a map of packet name to its protocol id.
REPORT = {
    "handshake": {"serverbound": {"minecraft:intention": {"protocol_id": 0}}},
    "status": {
        "serverbound": {"minecraft:status_request": {"protocol_id": 0}},
        # Inserted out of order on purpose: the file orders by protocol id, not by key.
        "clientbound": {
            "minecraft:status/pong": {"protocol_id": 1},
            "minecraft:status_response": {"protocol_id": 0},
        },
    },
    "play": {"clientbound": {"minecraft:keep_alive": {"protocol_id": 0}}},
}


class GeneratePacketIdsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.report = self.folder / "packets.json"
        self.write_report(REPORT)
        self.out = self.folder / "ids.rs"
        patcher = mock.patch.object(generate_packet_ids.lab, "version_info", return_value=VERSION)
        patcher.start()
        self.addCleanup(patcher.stop)
        # The behavioral tests need no Rust toolchain: the layout step is identity unless a test wants the real one.
        self.format_patch = mock.patch.object(generate_packet_ids, "format_rust", side_effect=lambda text: text)
        self.format_patch.start()
        self.format_stopped = False
        self.addCleanup(self.stop_format_patch)

    def stop_format_patch(self):
        if not self.format_stopped:
            self.format_patch.stop()
            self.format_stopped = True

    def write_report(self, report):
        self.report.write_text(json.dumps(report))

    def render(self):
        return generate_packet_ids.render(self.report)

    def main(self, *arguments):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as errors:
            status = generate_packet_ids.main(["--report", str(self.report), "--out", str(self.out), *arguments])
        return status, errors.getvalue()

    def test_unqualified_packet_id_names_itself(self):
        with self.assertRaisesRegex(ValueError, "unqualified packet id: unqualified_name"):
            generate_packet_ids.const_name("unqualified_name")

    def test_qualified_packet_id_becomes_a_const_name(self):
        self.assertEqual(generate_packet_ids.const_name("minecraft:clientbound/status/ping"), "CLIENTBOUND_STATUS_PING")

    def test_render_states_the_protocol_the_jar_says(self):
        first = self.render().splitlines()[0]
        self.assertEqual(first, "//! Packet ids per connection state and direction for protocol 777 (26.3).")

    def test_render_gives_every_packet_its_id_and_a_name(self):
        text = self.render()
        self.assertIn("pub mod handshake {", text)
        self.assertIn("    pub mod serverbound {", text)
        self.assertIn("        pub const INTENTION: i32 = 0;", text)
        self.assertIn('        pub const NAMES: &[&str] = &["intention"];', text)
        self.assertIn("        pub const KEEP_ALIVE: i32 = 0;", text)

    def test_render_orders_by_protocol_id_not_by_name(self):
        text = self.render()
        response = text.index("pub const STATUS_RESPONSE: i32 = 0;")
        pong = text.index("pub const STATUS_PONG: i32 = 1;")
        self.assertLess(response, pong)
        self.assertIn('pub const NAMES: &[&str] = &["status_response", "status/pong"];', text)

    def test_render_maps_each_state_and_direction_to_its_names(self):
        text = self.render()
        self.assertIn(
            "        (State::Handshake, Direction::Serverbound) => handshake::serverbound::NAMES,", text
        )
        self.assertIn("        (State::Play, Direction::Clientbound) => play::clientbound::NAMES,", text)
        self.assertTrue(text.endswith("}\n"))

    def test_a_report_that_skips_an_id_is_refused(self):
        self.write_report({"play": {"clientbound": {"minecraft:keep_alive": {"protocol_id": 3}}}})
        with self.assertRaises(AssertionError):
            self.render()

    def test_write_puts_the_rendered_file_in_place(self):
        status, _ = self.main()
        self.assertEqual(status, 0)
        self.assertEqual(self.out.read_text(), self.render())

    def test_write_lays_the_file_out_with_rustfmt(self):
        self.stop_format_patch()
        with mock.patch.object(generate_packet_ids, "format_rust", side_effect=lambda text: "// laid out\n" + text):
            status, _ = self.main()
        self.assertEqual(status, 0)
        self.assertEqual(self.out.read_text(), "// laid out\n" + self.render())

    @unittest.skipUnless(shutil.which("rustfmt"), "rustfmt is not installed")
    def test_the_check_compares_the_rustfmt_layout_the_repository_holds(self):
        self.stop_format_patch()
        # A list rustfmt wraps: the raw render and the committed layout differ, and only the latter is current.
        self.write_report({"play": {"clientbound": {
            f"minecraft:packet_number_{i}": {"protocol_id": i} for i in range(12)}}})
        status, _ = self.main()
        self.assertEqual(status, 0)
        laid_out = self.out.read_text()
        self.assertNotEqual(laid_out, self.render())
        self.assertEqual(self.main("--check")[0], 0, "the committed layout is the one the check holds")
        self.out.write_text(self.render())
        self.assertEqual(self.main("--check")[0], 1, "unformatted output is stale, not current")

    def test_check_passes_on_a_file_that_matches_the_report(self):
        self.main()
        status, errors = self.main("--check")
        self.assertEqual(status, 0)
        self.assertEqual(errors, "")

    def test_check_names_a_file_that_differs_and_leaves_it_alone(self):
        stale = "//! an older report\n"
        self.out.write_text(stale)
        status, errors = self.main("--check")
        self.assertEqual(status, 1)
        self.assertIn(f"{self.out} does not match {self.report}; run tools/generate_packet_ids.py", errors)
        self.assertEqual(self.out.read_text(), stale)

    def test_check_fails_when_the_file_is_missing(self):
        status, errors = self.main("--check")
        self.assertEqual(status, 1)
        self.assertIn("run tools/generate_packet_ids.py", errors)
        self.assertFalse(self.out.exists())


if __name__ == "__main__":
    unittest.main()
