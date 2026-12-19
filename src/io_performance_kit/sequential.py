from dataclasses import dataclass
from math import ceil
from pathlib import Path
import os
from statistics import median
import tempfile
from time import perf_counter_ns
from typing import Callable, Iterable, Optional, Union


@dataclass(frozen=True)
class ReadObservation:
    bytes_read: int
    elapsed_ns: int

    @property
    def bytes_transferred(self) -> int:
        return self.bytes_read

    @property
    def mebibytes_per_second(self) -> float:
        if self.elapsed_ns <= 0:
            raise ValueError("elapsed time must be positive")
        return (self.bytes_read / (1024 * 1024)) / (self.elapsed_ns / 1_000_000_000)


@dataclass(frozen=True)
class WriteObservation:
    bytes_written: int
    elapsed_ns: int
    synchronized: bool
    pattern: str = "zero"

    @property
    def bytes_transferred(self) -> int:
        return self.bytes_written

    @property
    def mebibytes_per_second(self) -> float:
        if self.elapsed_ns <= 0:
            raise ValueError("elapsed time must be positive")
        return (self.bytes_written / (1024 * 1024)) / (self.elapsed_ns / 1_000_000_000)


@dataclass(frozen=True)
class ThroughputSummary:
    pass_count: int
    total_bytes: int
    minimum_bytes_per_pass: int
    maximum_bytes_per_pass: int
    consistent_transfer_size: bool
    total_elapsed_ns: int
    median_elapsed_ns: float
    p95_elapsed_ns: int
    aggregate_mib_per_second: float
    minimum_mib_per_second: float
    first_quartile_mib_per_second: float
    median_mib_per_second: float
    median_absolute_deviation_mib_per_second: float
    relative_median_absolute_deviation: Optional[float]
    maximum_mib_per_second: float
    relative_range: Optional[float]


def measure_sequential_reads(
    path: Union[str, Path],
    *,
    chunk_size: int = 1024 * 1024,
    passes: int = 1,
    warmup_passes: int = 0,
    clock: Callable[[], int] = perf_counter_ns,
) -> list[ReadObservation]:
    if chunk_size < 1:
        raise ValueError("chunk_size must be positive")
    if passes < 1:
        raise ValueError("passes must be positive")
    if warmup_passes < 0:
        raise ValueError("warmup_passes must be non-negative")

    target = Path(path)
    observations: list[ReadObservation] = []
    for pass_index in range(warmup_passes + passes):
        before = target.stat()
        expected_bytes = before.st_size
        total = 0
        started = clock()
        with target.open("rb", buffering=0) as source:
            opened = os.fstat(source.fileno())
            if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
                raise ValueError("file identity changed during a read pass")
            if (opened.st_mtime_ns, opened.st_ctime_ns) != (
                before.st_mtime_ns, before.st_ctime_ns
            ):
                raise ValueError("file metadata changed during a read pass")
            while chunk := source.read(chunk_size):
                total += len(chunk)
        elapsed = clock() - started
        after = target.stat()
        if total != expected_bytes or after.st_size != expected_bytes:
            raise ValueError("file size changed during a read pass")
        if (after.st_dev, after.st_ino) != (before.st_dev, before.st_ino):
            raise ValueError("file identity changed during a read pass")
        if (after.st_mtime_ns, after.st_ctime_ns) != (
            before.st_mtime_ns, before.st_ctime_ns
        ):
            raise ValueError("file metadata changed during a read pass")
        if elapsed <= 0:
            raise ValueError("clock must advance during a read")
        if pass_index >= warmup_passes:
            observations.append(ReadObservation(total, elapsed))
    return observations


def measure_sequential_writes(
    directory: Union[str, Path],
    *,
    total_bytes: int,
    chunk_size: int = 1024 * 1024,
    passes: int = 1,
    warmup_passes: int = 0,
    synchronize: bool = False,
    pattern: str = "zero",
    clock: Callable[[], int] = perf_counter_ns,
) -> list[WriteObservation]:
    if total_bytes < 1 or chunk_size < 1:
        raise ValueError("total_bytes and chunk_size must be positive")
    if passes < 1:
        raise ValueError("passes must be positive")
    if warmup_passes < 0:
        raise ValueError("warmup_passes must be non-negative")
    if pattern not in ("zero", "random"):
        raise ValueError("pattern must be 'zero' or 'random'")
    target = Path(directory)
    if not target.is_dir():
        raise ValueError("directory must exist")

    buffer_size = min(chunk_size, total_bytes)
    chunk = bytes(buffer_size) if pattern == "zero" else os.urandom(buffer_size)
    observations: list[WriteObservation] = []
    for pass_index in range(warmup_passes + passes):
        with tempfile.NamedTemporaryFile(dir=target, prefix=".io-perf-", buffering=0) as output:
            written = 0
            started = clock()
            while written < total_bytes:
                next_size = min(len(chunk), total_bytes - written)
                transferred = output.write(memoryview(chunk)[:next_size])
                if transferred is None or transferred <= 0:
                    raise OSError("write made no progress")
                written += transferred
            if synchronize:
                os.fsync(output.fileno())
            elapsed = clock() - started
        if elapsed <= 0:
            raise ValueError("clock must advance during a write")
        if pass_index >= warmup_passes:
            observations.append(WriteObservation(written, elapsed, synchronize, pattern))
    return observations


def summarize_throughput(
    observations: Iterable[Union[ReadObservation, WriteObservation]],
) -> ThroughputSummary:
    items = list(observations)
    if not items:
        raise ValueError("at least one observation is required")
    if len({type(item) for item in items}) != 1:
        raise ValueError("read and write observations require separate summaries")
    if isinstance(items[0], WriteObservation) and len(
        {(item.synchronized, item.pattern) for item in items}
    ) != 1:
        raise ValueError("write observations must use the same sync and pattern settings")
    rates = sorted(item.mebibytes_per_second for item in items)
    transfer_sizes = [item.bytes_transferred for item in items]
    total_bytes = sum(item.bytes_transferred for item in items)
    total_elapsed_ns = sum(item.elapsed_ns for item in items)
    elapsed_samples = sorted(item.elapsed_ns for item in items)
    middle = median(rates)
    median_absolute_deviation = median(abs(rate - middle) for rate in rates)
    return ThroughputSummary(
        pass_count=len(rates),
        total_bytes=total_bytes,
        minimum_bytes_per_pass=min(transfer_sizes),
        maximum_bytes_per_pass=max(transfer_sizes),
        consistent_transfer_size=len(set(transfer_sizes)) == 1,
        total_elapsed_ns=total_elapsed_ns,
        median_elapsed_ns=median(elapsed_samples),
        p95_elapsed_ns=elapsed_samples[ceil(0.95 * len(elapsed_samples)) - 1],
        aggregate_mib_per_second=(total_bytes / (1024 * 1024))
        / (total_elapsed_ns / 1_000_000_000),
        minimum_mib_per_second=rates[0],
        first_quartile_mib_per_second=rates[ceil(0.25 * len(rates)) - 1],
        median_mib_per_second=middle,
        median_absolute_deviation_mib_per_second=median_absolute_deviation,
        relative_median_absolute_deviation=(
            median_absolute_deviation / middle if middle > 0 else None
        ),
        maximum_mib_per_second=rates[-1],
        relative_range=(rates[-1] - rates[0]) / middle if middle > 0 else None,
    )
