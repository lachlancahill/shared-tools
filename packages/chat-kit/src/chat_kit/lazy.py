"""
Imports that wait until they are first used (research/0035, 0076 D3).

On Cloud Run an import is read off a lazily streamed image, so what the first
response does not need is most of a cold start: `google.cloud.firestore` alone
brings ~49 MB of shared objects. `LazyModule` keeps `firestore.X` written as it
always was and moves the cost to the first use.

The provider SDKs share one lock. Two requests on a cold instance importing the same
SDK by different routes deadlocked inside Python's own import locks, which Python
reports by raising `_DeadlockError` in one of them: new chats went unnamed that way
(0076). A LazyModule has a lock of its own, so a database call never waits for an SDK.
"""

import threading
from importlib import import_module
from types import ModuleType

_sdk_lock = threading.Lock()


class LazyModule:
    """A module imported at its first attribute access."""

    def __init__(self, name: str):
        self._name = name
        self._module: ModuleType | None = None
        self._lock = threading.Lock()

    def __getattr__(self, attribute: str):
        if self._module is None:
            with self._lock:
                self._module = import_module(self._name)
        return getattr(self._module, attribute)


firestore = LazyModule("google.cloud.firestore")
google_exceptions = LazyModule("google.api_core.exceptions")


def _load_sdk(*names: str) -> ModuleType:
    """Import every module named, and return the first."""
    with _sdk_lock:
        return [import_module(name) for name in names][0]


def load_openai() -> ModuleType:
    """The OpenAI SDK, with the two resources its clients otherwise import on first use."""
    return _load_sdk("openai", "openai.resources.chat", "openai.resources.responses")


def load_anthropic() -> ModuleType:
    """The Anthropic SDK, likewise."""
    return _load_sdk("anthropic", "anthropic.resources.messages")
