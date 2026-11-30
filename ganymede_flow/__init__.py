"""Ganymede: typed agent workflows in a small language of their own, with declared capabilities, budgets, and runs that
pause and resume.

    import ganymede_flow
    with ganymede_flow.load("my-app") as app:
        r = app.run("triage", "I was charged twice!")

See ganymede_flow/api.py for the Python API, or run `gmd --help` for the command line.
"""
__version__ = "0.8.0"

_API = ("load", "run", "Project", "RunResult", "GanymedeCheckError", "GanymedeUsageError", "RunFailed")
__all__ = ["__version__", *_API]


def __getattr__(name):                 # loaded on first use: `import ganymede_flow` stays cheap and cycle-free
    if name in _API:
        from . import api
        return getattr(api, name)
    raise AttributeError(f"module 'ganymede_flow' has no attribute {name!r}")
