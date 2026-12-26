import os
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from io_performance_kit.__main__ import main

from io_performance_kit import (
    ReadObservation,
    WriteObservation,
    measure_sequential_reads,
    measure_sequential_writes,
    summarize_throughput,
)


class FakeClock:
    def __init__(self, values: list[int]) -> None:
        self._values = iter(values)

    def __call__(self) -> int:
        return next(self._values)


class SequentialReadTests(unittest.TestCase):
    def test_cli_reports_invalid_read_configuration_without_traceback(self) -> None:
        errors = StringIO()
        with patch(
            "sys.argv", ["io-performance-kit", "read", "missing", "--passes", "0"]
        ), redirect_stderr(errors), self.assertRaises(SystemExit) as exit_context:
            main()
        self.assertEqual(exit_context.exception.code, 2)
        self.assertIn("passes must be positive", errors.getvalue())
        self.assertNotIn("Traceback", errors.getvalue())

    def test_retries_short_writes_and_counts_transferred_bytes(self) -> None:
        class ShortWriter:
            def __init__(self) -> None:
                self.data = bytearray()

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def write(self, data):
                self.data.extend(data[:2])
                return min(len(data), 2)

        writer = ShortWriter()
        with tempfile.TemporaryDirectory() as directory:
            with patch("io_performance_kit.sequential.tempfile.NamedTemporaryFile", return_value=writer):
                result = measure_sequential_writes(
                    directory, total_bytes=5, chunk_size=4,
                    clock=FakeClock([0, 10]),
                )[0]
        self.assertEqual(result.bytes_written, 5)
        self.assertEqual(bytes(writer.data), bytes(5))

    def test_rejects_write_that_makes_no_progress(self) -> None:
        class StalledWriter:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def write(self, data):
                return 0

        with tempfile.TemporaryDirectory() as directory:
            with patch(
                "io_performance_kit.sequential.tempfile.NamedTemporaryFile",
                return_value=StalledWriter(),
            ):
                with self.assertRaisesRegex(OSError, "no progress"):
                    measure_sequential_writes(directory, total_bytes=1)

    def test_counts_every_byte_across_passes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sample.bin"
            path.write_bytes(b"abcdefghij")
            results = measure_sequential_reads(
                path,
                chunk_size=4,
                passes=2,
                clock=FakeClock([0, 10, 20, 40]),
            )
        self.assertEqual([item.bytes_read for item in results], [10, 10])
        self.assertEqual([item.elapsed_ns for item in results], [10, 20])

    def test_computes_binary_throughput(self) -> None:
        result = ReadObservation(1024 * 1024, 1_000_000_000)
        self.assertEqual(result.mebibytes_per_second, 1.0)

    def test_rejects_file_growth_during_read_pass(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sample.bin"
            path.write_bytes(b"abc")
            calls = iter([0, 10])

            def clock() -> int:
                tick = next(calls)
                if tick == 10:
                    path.write_bytes(b"abcd")
                return tick

            with self.assertRaisesRegex(ValueError, "file size changed"):
                measure_sequential_reads(path, clock=clock)

    def test_rejects_same_size_file_replacement_during_read_pass(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sample.bin"
            replacement = Path(directory) / "replacement.bin"
            path.write_bytes(b"abc")
            replacement.write_bytes(b"xyz")
            ticks = iter([0, 10])

            def clock() -> int:
                tick = next(ticks)
                if tick == 10:
                    os.replace(replacement, path)
                return tick

            with self.assertRaisesRegex(ValueError, "file identity changed"):
                measure_sequential_reads(path, clock=clock)

    def test_rejects_same_size_edit_during_read_pass(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sample.bin"
            path.write_bytes(b"abc")
            original = path.stat()
            ticks = iter([0, 10])

            def clock() -> int:
                tick = next(ticks)
                if tick == 10:
                    path.write_bytes(b"xyz")
                    os.utime(
                        path,
                        ns=(original.st_atime_ns, original.st_mtime_ns + 1_000_000_000),
                    )
                return tick

            with self.assertRaisesRegex(ValueError, "file metadata changed"):
                measure_sequential_reads(path, clock=clock)

    def test_discards_read_warmup_observations(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sample.bin"
            path.write_bytes(b"abcdefghij")
            results = measure_sequential_reads(
                path,
                passes=1,
                warmup_passes=1,
                clock=FakeClock([0, 10, 20, 50]),
            )
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].elapsed_ns, 30)

    def test_validates_configuration(self) -> None:
        with self.assertRaises(ValueError):
            measure_sequential_reads("missing", chunk_size=0)
        with self.assertRaises(ValueError):
            measure_sequential_reads("missing", warmup_passes=-1)

    def test_writes_exact_bytes_and_removes_temporary_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            results = measure_sequential_writes(
                directory,
                total_bytes=10,
                chunk_size=4,
                passes=2,
                clock=FakeClock([0, 10, 20, 40]),
            )
            self.assertEqual(list(Path(directory).iterdir()), [])
        self.assertEqual([item.bytes_written for item in results], [10, 10])
        self.assertEqual([item.elapsed_ns for item in results], [10, 20])

    def test_validates_write_configuration(self) -> None:
        with self.assertRaises(ValueError):
            measure_sequential_writes("missing", total_bytes=1)
        with self.assertRaises(ValueError):
            measure_sequential_writes("missing", total_bytes=1, warmup_passes=-1)
        with self.assertRaisesRegex(ValueError, "pattern"):
            measure_sequential_writes("missing", total_bytes=1, pattern="unknown")

    def test_random_write_pattern_is_generated_once_before_timing(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch(
            "io_performance_kit.sequential.os.urandom", return_value=b"abcd"
        ) as random_bytes:
            results = measure_sequential_writes(
                directory,
                total_bytes=10,
                chunk_size=4,
                passes=2,
                pattern="random",
                clock=FakeClock([0, 10, 20, 40]),
            )
        random_bytes.assert_called_once_with(4)
        self.assertEqual([item.pattern for item in results], ["random", "random"])
        self.assertEqual([item.bytes_written for item in results], [10, 10])

    def test_discards_write_warmup_and_removes_both_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            results = measure_sequential_writes(
                directory,
                total_bytes=10,
                passes=1,
                warmup_passes=1,
                clock=FakeClock([0, 10, 20, 50]),
            )
            self.assertEqual(list(Path(directory).iterdir()), [])
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].elapsed_ns, 30)

    def test_summarizes_variation_across_passes(self) -> None:
        observations = [
            ReadObservation(1024 * 1024, 1_000_000_000),
            ReadObservation(2 * 1024 * 1024, 1_000_000_000),
            ReadObservation(3 * 1024 * 1024, 1_000_000_000),
        ]
        summary = summarize_throughput(observations)
        self.assertEqual(summary.pass_count, 3)
        self.assertEqual(summary.total_bytes, 6 * 1024 * 1024)
        self.assertEqual(summary.minimum_bytes_per_pass, 1024 * 1024)
        self.assertEqual(summary.maximum_bytes_per_pass, 3 * 1024 * 1024)
        self.assertFalse(summary.consistent_transfer_size)
        self.assertEqual(summary.total_elapsed_ns, 3_000_000_000)
        self.assertEqual(summary.median_elapsed_ns, 1_000_000_000)
        self.assertEqual(summary.p95_elapsed_ns, 1_000_000_000)
        self.assertEqual(summary.aggregate_mib_per_second, 2.0)
        self.assertEqual(summary.median_mib_per_second, 2.0)
        self.assertEqual(
            summary.median_absolute_deviation_mib_per_second,
            1.0,
        )
        self.assertEqual(summary.relative_median_absolute_deviation, 0.5)
        self.assertEqual(summary.relative_range, 1.0)

    def test_rejects_mixed_workloads_in_one_summary(self) -> None:
        read = ReadObservation(1024, 100)
        write = WriteObservation(1024, 100, False)
        with self.assertRaisesRegex(ValueError, "separate summaries"):
            summarize_throughput([read, write])
        with self.assertRaisesRegex(ValueError, "same sync and pattern"):
            summarize_throughput([write, WriteObservation(1024, 100, True)])

    def test_median_dispersion_resists_one_slow_pass(self) -> None:
        observations = [
            ReadObservation(1024 * 1024, 1_000_000_000),
            ReadObservation(1024 * 1024, 1_000_000_000),
            ReadObservation(1024 * 1024, 10_000_000_000),
        ]
        summary = summarize_throughput(observations)
        self.assertEqual(summary.median_mib_per_second, 1.0)
        self.assertEqual(
            summary.median_absolute_deviation_mib_per_second,
            0.0,
        )
        self.assertEqual(summary.relative_median_absolute_deviation, 0.0)
        self.assertEqual(summary.relative_range, 0.9)

    def test_aggregate_rate_weights_passes_by_elapsed_time(self) -> None:
        observations = [
            ReadObservation(1024 * 1024, 1_000_000_000),
            ReadObservation(1024 * 1024, 3_000_000_000),
        ]
        summary = summarize_throughput(observations)
        self.assertEqual(summary.total_bytes, 2 * 1024 * 1024)
        self.assertEqual(summary.total_elapsed_ns, 4_000_000_000)
        self.assertEqual(summary.aggregate_mib_per_second, 0.5)
        self.assertAlmostEqual(summary.median_mib_per_second, 2 / 3)

    def test_reports_consistent_transfer_sizes(self) -> None:
        summary = summarize_throughput(
            [
                ReadObservation(1024, 100),
                ReadObservation(1024, 200),
            ]
        )

        self.assertEqual(summary.minimum_bytes_per_pass, 1024)
        self.assertEqual(summary.maximum_bytes_per_pass, 1024)
        self.assertTrue(summary.consistent_transfer_size)

    def test_pass_duration_p95_uses_nearest_rank(self) -> None:
        summary = summarize_throughput(
            [
                ReadObservation(1024, elapsed_ns)
                for elapsed_ns in range(1, 21)
            ]
        )

        self.assertEqual(summary.median_elapsed_ns, 10.5)
        self.assertEqual(summary.p95_elapsed_ns, 19)

    def test_lower_quartile_rate_uses_nearest_rank(self) -> None:
        summary = summarize_throughput(
            [
                ReadObservation(rate * 1024 * 1024, 1_000_000_000)
                for rate in range(1, 21)
            ]
        )

        self.assertEqual(summary.first_quartile_mib_per_second, 5)

    def test_rejects_empty_throughput_summary(self) -> None:
        with self.assertRaises(ValueError):
            summarize_throughput([])

    def test_zero_throughput_has_undefined_relative_variation(self) -> None:
        summary = summarize_throughput(
            [
                ReadObservation(0, 1_000_000_000),
                ReadObservation(0, 2_000_000_000),
            ]
        )

        self.assertEqual(summary.aggregate_mib_per_second, 0)
        self.assertEqual(summary.median_mib_per_second, 0)
        self.assertIsNone(summary.relative_median_absolute_deviation)
        self.assertIsNone(summary.relative_range)


if __name__ == "__main__":
    unittest.main()
