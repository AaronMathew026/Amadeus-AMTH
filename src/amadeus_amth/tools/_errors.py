"""The contract every tool module keeps: a failure comes back to the model as
an "Error: ..." string it can read and act on, instead of unwinding into the
tool-call loop.

Each module builds its own decorator from this, naming what it expects:

  own      its own error types, whose message is already written for the
           model: "Error: <message>"
  failed   types reported with the tool's name: "Error: <tool> failed: <e>"
  special  (types, format) pairs for errors that need their own wording;
           format(tool_name, error) returns the string. Checked first, in
           order, so a subclass (HTTPError under OSError) can be singled out.

Anything else still raises; Amadeus.run_tool reports it.
"""

import functools


def tool_errors(own=(), failed=(), special=()):
    def decorate(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except Exception as e:
                for types, fmt in special:
                    if isinstance(e, types):
                        return fmt(fn.__name__, e)
                if isinstance(e, own):
                    return f"Error: {e}"
                if isinstance(e, failed):
                    return f"Error: {fn.__name__} failed: {e}"
                raise

        return wrapper

    return decorate
