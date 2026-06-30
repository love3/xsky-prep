"""storagebench - a tiny shared toolkit for the XSKY storage-test demos.

Provides latency/throughput metrics (P50/P90/P99/P999), workload generators
(Zipfian hotspot, hot/cold, IO-size mix), and report generation (console/md/html/json).
Pure Python, no third-party deps -> runs on macOS and Linux out of the box.
"""
from .metrics import BenchResult, Counters, Histogram, LatencyStats, percentile
from .report import console_table, to_markdown, write_report
from .workload import HotCold, IOSizeMix, Zipf, rand_bytes

__all__ = [
    "Histogram", "Counters", "BenchResult", "LatencyStats", "percentile",
    "Zipf", "HotCold", "IOSizeMix", "rand_bytes",
    "console_table", "to_markdown", "write_report",
]
