"""sorting — spike sorting of converted recordings.

``__version__`` is required because this package defines SpikeInterface
recordings (``recording.artifact_utils.LazyArtifactRepairRecording``). Parallel
steps such as computing waveforms rebuild that recording in worker processes,
and SpikeInterface then checks ``packaging.version.parse(<top package>.__version__)``.
Without it every worker dies with AttributeError and the parent waits forever.
"""

__version__ = "0.1.0"
