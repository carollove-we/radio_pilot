"""Check the distribution DSP stack as imported by the project venv."""

import sys
from importlib.util import find_spec
from pathlib import Path


def main():
    if sys.prefix == sys.base_prefix:
        raise SystemExit("Run the DSP runtime check with the project .venv/bin/python.")

    roots = {}
    for name in ("gnuradio", "numpy", "scipy", "matplotlib"):
        spec = find_spec(name)
        if spec is None or not spec.origin:
            raise SystemExit(f"{name} is missing. Install the distribution package and run make sync.")
        roots[name] = Path(spec.origin).resolve().parents[1]
    if len(set(roots.values())) != 1 or not roots["gnuradio"].is_relative_to(
        Path(sys.base_prefix).resolve()
    ):
        details = "\n".join(f"  {name} {root}" for name, root in roots.items())
        raise SystemExit(f"DSP packages must share the distribution's package directory.\n{details}")

    import matplotlib
    import numpy
    import scipy
    from gnuradio import blocks, gr

    graph = gr.top_block()
    sink = blocks.vector_sink_f()
    graph.connect(blocks.vector_source_f([0.25, 0.5]), sink)
    graph.run()
    if tuple(sink.data()) != (0.25, 0.5):
        raise SystemExit("The GNU Radio smoke test returned unexpected samples.")
    print(f"Python {sys.executable}")
    print(f"GNU Radio {gr.version()}, NumPy {numpy.__version__}, "
          f"SciPy {scipy.__version__}, Matplotlib {matplotlib.__version__}")
    print(f"DSP packages {roots['gnuradio']}")


if __name__ == "__main__":
    main()
