"""Make the ``src`` layout importable no matter how pytest is invoked.

The repository also has a ``cmdai.py`` launcher at its root, which shadows the
``cmdai`` package if the root directory wins the import order.  Putting ``src``
first keeps ``import cmdai.core...`` pointing at the real package.
"""

import os
import sys

_SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
if _SRC in sys.path:
    sys.path.remove(_SRC)
sys.path.insert(0, _SRC)
