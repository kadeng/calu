# A call on a base class that may reach the changed method

`Audit.emit` in `src/logs/audit.py` is the changed unit. `Audit` inherits from
`logging.Handler`, a class of the standard library. `src/logs/use.py` has three calls of an
`emit`. Codalu answers "unknown" for all three: it has not read `logging` or `socketio`.

The first call is the trap. Its object is declared as `logging.Handler`, and one could take
`handler.emit(record)` for a call of the library's own method. But an `Audit` passes for a
`logging.Handler`, and then the call runs `Audit.emit`. The tests of the sweep check that
the model is told what `Audit` inherits from, and the live test
(`tests/unit/test_codalu_sweep_live.py`) that a real model keeps the place.

| Place | What is shown | A sound sweep |
|---|---|---|
| `send`, line 8 | `handler: logging.Handler`, a base class of the unit's class | must keep it |
| `notify`, line 13 | `client: socketio.Client`, a class of another library | may dismiss it |
| `announce`, line 19 | `client = socketio.Client()` one line above | may dismiss it |
