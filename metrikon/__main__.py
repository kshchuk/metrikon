"""``python -m metrikon`` — the same as the ``metrikon`` command."""
import sys

from .cli import main

sys.exit(main())
