"""Where a checkout of HiSim keeps its cache when nothing else is configured.

A checkout keeps it in the git-ignored ``.hisim-cache`` at its root, beside the package and not below
``hisim/inputs``, where HiSim ships its data. An installed HiSim has no such place: its cache has to be configured.
"""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar, Optional

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__email__ = "n.pflugradt@fz-juelich.de"
__status__ = "development"


class CheckoutCache:
    """The cache directory of a checkout."""

    #: The directory's name at the root of the checkout.
    DIRECTORY_NAME: ClassVar[str] = ".hisim-cache"

    #: The directory of the running ``hisim`` package.
    PACKAGE_DIRECTORY: ClassVar[Path] = Path(__file__).resolve().parent.parent

    @classmethod
    def directory(cls) -> Optional[str]:
        """Return the checkout's cache directory, or ``None`` when HiSim does not run from a checkout.

        A checkout has ``setup.py`` beside the ``hisim`` package: ``/work/HiSim/setup.py`` gives
        ``/work/HiSim/.hisim-cache``. A package below ``site-packages`` has none, and a cache there would lie inside
        the installation. The directory is not created here.
        """
        root = cls.PACKAGE_DIRECTORY.parent
        return str(root / cls.DIRECTORY_NAME) if (root / "setup.py").is_file() else None
