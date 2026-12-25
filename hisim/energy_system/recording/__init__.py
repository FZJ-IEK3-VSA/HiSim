"""Recording a Python setup as an energy-system file: the direction the executor does not run.

Everything in :mod:`hisim.energy_system` reads a file and builds a system from it. This subpackage
runs the other way: it takes a system a Python ``setup_function`` has already built and writes the
file that describes it. That is what turns twenty-odd Python setups into declarative twins without
anybody retyping them, and it is why the recorder observes a run rather than parsing source — the
setups compute, and the only thing that reliably knows what they computed is the objects they left
behind.

Three stages, in this order, and separate on purpose:

    - :mod:`hisim.energy_system.recording.observe` — a live, wired simulator into plain data. The
      only stage that touches HiSim's runtime, and it touches it read-only.
    - :mod:`hisim.energy_system.recording.builder` — that data into an ``EnergySystemFile``. Pure,
      which is where every test of the recorder's judgement lives, helped by
      :mod:`~hisim.energy_system.recording.names` (can this component be addressed at all),
      :mod:`~hisim.energy_system.recording.configs` (preset plus deviation, or a full block) and
      :mod:`~hisim.energy_system.recording.inputs` (bare item, aggregator feed or explicit wire).
    - :mod:`hisim.energy_system.recording.session` — the order they run in, the comment header a
      recorded file carries, and the check that the file really builds again, helped by
      :mod:`~hisim.energy_system.recording.parameters`, which decides whether the run's parameters
      are already described by a file beside it or need one of their own.

What a recording never contains is as much of the definition as what it does. No
``sizing_sources``, because which provider answered a fact is a decision the binding rule makes for
itself; no ``groups`` and no ``variants``, because which parts of a household belong together is a
judgement a person makes and not something one run can be asked about.

It also leaves fields out (A-P3.1). A twin is an authored file, not a transcript: a field a law
computed, and whose facts the recorded system itself declares a provider for, is written nowhere
at all, so the preset's own ``AUTO`` stands and the file re-sizes for a different building instead
of reproducing one archetype. ``preset: rooftop`` already says the array is sized from the roof,
and a line restating that in order to annotate it is not written; the run's value lives in the
realized record, which states it per field with its law and its provider. A field the setup
assigned stays a number, and so does one whose fact has no provider in this system yet — that line
keeps a comment saying which, and it disappears on the re-record that follows that provider's
conversion. Every omission is then held to its word: the session resolves the file it just wrote
and fails the recording if a field comes back as anything but the number the run produced.

This subpackage is deliberately not re-exported by :mod:`hisim.energy_system`. Reading a file must
stay possible without importing HiSim's component tree, and a recorder necessarily imports it.
"""

from hisim.energy_system.recording.builder import EnergySystemBuilder, PortablePathGuard, build
from hisim.energy_system.recording.child_recorder import ChildRecorder
from hisim.energy_system.recording.configs import (
    EntryConfigWriter,
    FactProviders,
    SizedFieldDecision,
)
from hisim.energy_system.recording.inputs import InputItemWriter
from hisim.energy_system.recording.names import RecordedNames
from hisim.energy_system.recording.parameters import (
    ParameterFileLibrary,
    ParameterFileName,
    ParameterFileWriter,
    ParameterNormalisation,
    ParameterReference,
    normalise_parameters,
)
from hisim.energy_system.recording.observe import (
    ObservedComponent,
    ObservedDispatch,
    ObservedFeed,
    RecordedSystem,
    observe,
)
from hisim.energy_system.recording.session import (
    RecordedFileWriter,
    RecordingResult,
    RecordingSession,
    record_setup,
)

__all__ = [
    "ChildRecorder",
    "EnergySystemBuilder",
    "EntryConfigWriter",
    "FactProviders",
    "InputItemWriter",
    "ObservedComponent",
    "ObservedDispatch",
    "ObservedFeed",
    "ParameterFileLibrary",
    "ParameterFileName",
    "ParameterFileWriter",
    "ParameterNormalisation",
    "ParameterReference",
    "PortablePathGuard",
    "RecordedFileWriter",
    "RecordedNames",
    "RecordedSystem",
    "RecordingResult",
    "RecordingSession",
    "SizedFieldDecision",
    "build",
    "normalise_parameters",
    "observe",
    "record_setup",
]
