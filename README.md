# io-performance-kit

Transparent, dependency-free tools for inspecting I/O performance. The first
increment measures sequential file reads while keeping the byte count and raw
elapsed time visible.

```bash
python -m io_performance_kit read ./large-test-file.bin --chunk-size 1048576 --passes 3
python -m io_performance_kit write ./scratch --total-bytes 67108864 --passes 3
python -m io_performance_kit write ./scratch --total-bytes 67108864 --pattern random --passes 3
python -m io_performance_kit read ./large-test-file.bin --passes 5 --summary
python -m io_performance_kit read ./large-test-file.bin --warmup-passes 1 --passes 5 --summary
```

The command emits JSON containing per-pass observations. It does not claim to
evict filesystem caches, so repeated passes may measure cached reads. Use a
representative file, record the storage environment, and interpret throughput
in that context.
Read passes reject a file whose size changes while it is measured. Replacement
with a different file identity is rejected even when the size matches. Keep
the input file stable during a run.
The read loop also compares modification and change timestamps before opening,
after opening, and after reading to catch many same-size edits. Filesystems may
have coarse timestamps, and metadata checks cannot prove that the bytes stayed
unchanged; record the file's provenance when comparing runs.

`--warmup-passes` performs and discards the requested number of passes before
recording observations. This can separate one-time setup effects from measured
passes, but read warm-ups also populate filesystem caches. Record the setting
with results rather than treating warm-up and cold-cache measurements as
equivalent. Summary output includes the configured warm-up count alongside the
retained observations.

The write loop accounts for short writes and fails if a writer makes no
progress, so the reported byte count reflects accepted bytes.
Write passes use a zero-filled buffer by default. `--pattern random` generates
one random buffer before timing and reuses it for every chunk and pass. This
avoids timing the generator and can reduce zero-page or compression effects,
but repeated chunks remain compressible; choose a representative chunk size
and compare runs only with the same pattern. Each write observation records it.
Write measurements use temporary files that are removed after every pass. Add
`--synchronize` to include an `fsync` call in the measured interval; without it,
results may primarily reflect operating-system buffering.

Summary mode preserves every raw observation and adds minimum, nearest-rank
lower-quartile, median, and maximum throughput, median absolute deviation (MAD),
relative MAD, relative range, total bytes,
total elapsed time, median and nearest-rank p95 pass duration, aggregate
throughput, and minimum and maximum bytes per pass. `consistent_transfer_size`
is true only when every retained pass moved the same number of bytes. A false
value can be intentional, but rate and duration comparisons then describe
different workloads and should be interpreted accordingly.
The Python summary API rejects mixed read/write observations and write passes
with different synchronization or data-pattern settings. Summarize those runs
separately so a combined rate does not hide a change in workload.
Relative MAD scales MAD by the median pass rate so variability can be compared
across throughput levels. It is robust to an isolated extreme pass, so inspect
the raw samples and range as well rather than treating a low MAD as proof of
stability.
Relative MAD and relative range are `null` when median throughput is zero,
because their denominator is undefined. This can occur for empty-file reads;
the absolute rates and byte counts remain available.

Aggregate throughput is computed from the combined bytes and duration, so long
passes carry their actual weight; it may differ from the median of the
individual pass rates. A wide relative range is a prompt to inspect the
environment, not a benchmark result to hide.

Pass-duration p95 exposes slower observed passes without converting them into a
rate. It is coarse for small sample counts and includes caching, scheduling,
filesystem, synchronization, and device effects. It is most comparable when
transfer sizes and measurement settings are consistent across passes.
The lower-quartile rate shows the slower side of the observed pass distribution
without relying only on the minimum. With few passes it is coarse, and it does
not predict future or cold-cache throughput.

Run tests with `PYTHONPATH=src python3 -m unittest discover -s tests`.
The CLI reports invalid options and file errors as usage errors without a Python
traceback; the measurement API still raises those exceptions for callers.
