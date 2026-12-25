"""ganymede-flow: typed agent workflows in a small language of their own, with declared capabilities, budgets, and runs that
pause and resume.

    import ganymede_flow
    with ganymede_flow.load("my-app") as app:
        r = app.run("triage", "I was charged twice!")

The public Python API is exactly the names in __all__, documented in docs/python-api.md. Every submodule
(ganymede_flow.parser, .journal, ...) is internal and may change in any release.
"""
__version__ = "1.8.4"

_API = ("load", "run", "Project", "RunResult", "GanymedeError", "GanymedeCheckError", "GanymedeUsageError",
        "RunFailed", "TestResult", "EvalResult", "FlowTester", "FlowFailed", "MockError", "ToolFailure")
__all__ = ["__version__", *_API]


def __getattr__(name):                 # loaded on first use: `import ganymede_flow` stays cheap and cycle-free
    if name in _API:
        from . import api
        return getattr(api, name)
    raise AttributeError(f"module 'ganymede_flow' has no attribute {name!r}")
