"""Backward-compatible entry point for the unified benchmark pipeline."""

from experiments.benchmark_pipeline import main

if __name__ == "__main__":
    raise SystemExit(main())
