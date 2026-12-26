"""Generic helper functions shared across tests."""
from typing import Optional, Protocol

from hisim.result_path_provider import ResultPathProvider, RunMode, detect_test_name


class _ResultPathProviderInstance(Protocol):
    """Minimal instance surface that :meth:`TestingUtils.get_result_directory` drives."""

    def configure(self, *, run_mode: RunMode, test_name: str) -> None:
        """Configure the provider for the given run mode and test name."""

    def get_result_directory_name(self) -> Optional[str]:
        """Return the configured result directory name, if any."""


class _ResultPathProviderFactory(Protocol):
    """Class-object surface of a result path provider (real provider or test stub)."""

    def reset_ambient(self) -> None:
        """Reset the provider's ambient state."""

    def current(self) -> _ResultPathProviderInstance:
        """Return the current provider instance."""


class TestingUtils:

    """Collection of generic helper functions for tests."""

    @staticmethod
    def get_result_directory(
        test_name: Optional[str] = None,
        provider: _ResultPathProviderFactory = ResultPathProvider,
    ) -> str:
        """Build a clean result directory under ``results/test/<test_name>`` for the running test.

        Resets the ambient result path provider and configures it in test mode. If ``test_name`` is
        not given it is detected from pytest's ``PYTEST_CURRENT_TEST`` environment variable, so each
        test automatically gets its own subdirectory of ``results``.

        The ``provider`` argument defaults to :class:`ResultPathProvider`; unit tests may inject a
        stub exposing ``reset_ambient()`` and ``current()`` to assert orchestration in isolation.
        """
        provider.reset_ambient()
        instance = provider.current()
        instance.configure(
            run_mode=RunMode.TEST,
            test_name=test_name or detect_test_name(),
        )
        result_directory = instance.get_result_directory_name()
        if result_directory is None:
            raise ValueError("Result directory could not be determined for test run.")
        return str(result_directory)
